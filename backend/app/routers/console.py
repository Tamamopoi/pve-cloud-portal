import asyncio
import json
import logging
import ssl
from typing import Literal

import websockets
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.database import get_db
from app.models import User, VM
from app.routers.helpers import client_ip_from_request
from app.schemas import ConsoleTicketOut
from app.security import console_ticket_store, get_current_user, is_personal_api_key_auth
from app.services.pve_client import PveError, pve_client

logger = logging.getLogger("pve_portal.console")
router = APIRouter(prefix="/api/v1", tags=["Web Console"])


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


@router.post("/vms/{vm_id}/console/ticket", response_model=ConsoleTicketOut)
async def issue_console_ticket(
    vm_id: int,
    request: Request,
    console_type: Literal["vnc", "term"] = Query(default="vnc"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    vm = db.get(VM, vm_id)
    if not vm:
        raise HTTPException(status_code=404, detail="虚拟机不存在")
    if vm.user_id != user.id and (user.role != "admin" or is_personal_api_key_auth(user)):
        raise HTTPException(status_code=403, detail="无权访问该虚拟机控制台")

    try:
        st = await pve_client.get_vm_status(vm.vmid)
        if st.get("status") != "running":
            raise HTTPException(status_code=409, detail="虚拟机未处于运行状态，请先开机后再打开控制台")
        if console_type == "vnc":
            pve_data = await pve_client.create_vnc_proxy(vm.vmid)
        else:
            pve_data = await pve_client.create_term_proxy(vm.vmid)
    except HTTPException:
        raise
    except PveError as exc:
        raise HTTPException(status_code=502, detail=f"获取 PVE 控制台会话失败: {exc}")

    ws_ticket = console_ticket_store.issue(
        vm_id=vm.id,
        vmid=vm.vmid,
        user_id=user.id,
        console_type=console_type,
        pve_data=pve_data,
        ttl=60,
    )
    record_audit(
        db,
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action=f"vm.console.{console_type}",
        target_type="vm",
        target_id=vm.id,
        detail={"vmid": vm.vmid},
        ip_address=client_ip_from_request(request),
    )
    return ConsoleTicketOut(
        ws_ticket=ws_ticket,
        console_type=console_type,
        ws_path=f"/api/v1/ws/console/{vm.id}/{console_type}?ticket={ws_ticket}",
        vnc_password=pve_data["ticket"] if console_type == "vnc" else None,
        expires_in=60,
    )


@router.websocket("/ws/console/{vm_id}/vnc")
async def vnc_console_ws(websocket: WebSocket, vm_id: int, ticket: str = Query(...)):
    entry = console_ticket_store.consume(ticket, vm_id=vm_id, console_type="vnc")
    if not entry:
        await websocket.close(code=4401, reason="Invalid or expired console ticket")
        return

    requested_protos = [
        p.strip() for p in websocket.headers.get("sec-websocket-protocol", "").split(",") if p.strip()
    ]
    chosen_proto = "binary" if "binary" in requested_protos else (requested_protos[0] if requested_protos else None)
    await websocket.accept(subprotocol=chosen_proto)

    pve_data = entry["pve_data"]
    upstream_url = pve_client.build_vnc_ws_url(entry["vmid"], pve_data["port"], pve_data["ticket"])
    headers = {"Cookie": f"PVEAuthCookie={pve_data['_pve_auth_cookie']}"}

    try:
        async with websockets.connect(
            upstream_url,
            ssl=_ssl_context(),
            additional_headers=headers,
            subprotocols=["binary"],
            max_size=None,
            ping_interval=20,
            ping_timeout=20,
        ) as upstream:
            async def client_to_upstream():
                try:
                    while True:
                        msg = await websocket.receive()
                        if msg["type"] == "websocket.disconnect":
                            break
                        if msg.get("bytes") is not None:
                            await upstream.send(msg["bytes"])
                        elif msg.get("text") is not None:
                            await upstream.send(msg["text"])
                except WebSocketDisconnect:
                    pass

            async def upstream_to_client():
                try:
                    async for data in upstream:
                        if isinstance(data, bytes):
                            await websocket.send_bytes(data)
                        else:
                            await websocket.send_text(data)
                except Exception:
                    pass

            t1 = asyncio.create_task(client_to_upstream())
            t2 = asyncio.create_task(upstream_to_client())
            _done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
    except Exception as exc:
        logger.warning("VNC proxy error for vm %s: %s", entry["vmid"], exc)
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


@router.websocket("/ws/console/{vm_id}/term")
async def term_console_ws(websocket: WebSocket, vm_id: int, ticket: str = Query(...)):
    entry = console_ticket_store.consume(ticket, vm_id=vm_id, console_type="term")
    if not entry:
        await websocket.close(code=4401, reason="Invalid or expired console ticket")
        return

    await websocket.accept()
    pve_data = entry["pve_data"]
    upstream_url = pve_client.build_vnc_ws_url(entry["vmid"], pve_data["port"], pve_data["ticket"])
    headers = {"Cookie": f"PVEAuthCookie={pve_data['_pve_auth_cookie']}"}

    try:
        async with websockets.connect(
            upstream_url,
            ssl=_ssl_context(),
            additional_headers=headers,
            subprotocols=["binary"],
            max_size=None,
            ping_interval=None,
        ) as upstream:
            # PVE termproxy handshake: "<user>:<ticket>\n" -> "OK"
            auth_line = f"{pve_data['user']}:{pve_data['ticket']}\n".encode("utf-8")
            await upstream.send(auth_line)
            first_reply = await asyncio.wait_for(upstream.recv(), timeout=10.0)
            reply_bytes = first_reply.encode("utf-8") if isinstance(first_reply, str) else first_reply
            if not reply_bytes.startswith(b"OK"):
                await websocket.send_text(f"\r\n[Terminal auth failed: {reply_bytes!r}]\r\n")
                return
            extra = reply_bytes[2:]
            if extra:
                await websocket.send_bytes(extra)

            async def client_to_upstream():
                try:
                    while True:
                        msg = await websocket.receive_text()
                        try:
                            obj = json.loads(msg)
                        except json.JSONDecodeError:
                            raw = msg.encode("utf-8")
                            await upstream.send(f"0:{len(raw)}:".encode("ascii") + raw)
                            continue
                        mtype = obj.get("type")
                        if mtype == "input":
                            raw = str(obj.get("data", "")).encode("utf-8")
                            await upstream.send(f"0:{len(raw)}:".encode("ascii") + raw)
                        elif mtype == "resize":
                            try:
                                cols = max(20, min(500, int(obj.get("cols", 80))))
                                rows = max(5, min(200, int(obj.get("rows", 24))))
                            except (ValueError, TypeError):
                                continue
                            await upstream.send(f"1:{cols}:{rows}:".encode("ascii"))
                except WebSocketDisconnect:
                    pass

            async def upstream_to_client():
                try:
                    async for data in upstream:
                        if isinstance(data, bytes):
                            await websocket.send_bytes(data)
                        else:
                            await websocket.send_text(data)
                except Exception:
                    pass

            async def keepalive():
                try:
                    while True:
                        await asyncio.sleep(25)
                        await upstream.send(b"2")
                except Exception:
                    pass

            t1 = asyncio.create_task(client_to_upstream())
            t2 = asyncio.create_task(upstream_to_client())
            t3 = asyncio.create_task(keepalive())
            _done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            t3.cancel()
            for task in pending:
                task.cancel()
    except Exception as exc:
        logger.warning("Termproxy error for vm %s: %s", entry["vmid"], exc)
    finally:
        try:
            await websocket.close()
        except Exception:
            pass

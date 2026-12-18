import asyncio
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit
from app.database import get_db
from app.models import Job, OsTemplate, User, VM
from app.routers.helpers import client_ip_from_request, fetch_vm_runtime, serialize_vm
from app.schemas import (
    EncryptedSecretEnvelopeOut,
    EncryptedSecretRequest,
    JobOut,
    OsTemplateOut,
    VmActionAccepted,
    VmCreateRequest,
    VmOut,
    VmPowerRequest,
    VmReinstallRequest,
    VmResetPasswordRequest,
    VmRuntimeStats,
)
from app.security import (
    decrypt_managed_secret,
    encrypt_secret_for_transit,
    generate_readable_password,
    get_current_user,
    is_personal_api_key_auth,
)
from app.services.pve_client import PveError, pve_client
from app.services.vm_manager import (
    delete_vm_and_cleanup,
    initiate_create_vm,
    initiate_reinstall_vm,
    reset_vm_root_password,
)

router = APIRouter(prefix="/api/v1", tags=["Virtual Machines"])


def _get_owned_vm(db: Session, vm_id: int, user: User) -> VM:
    vm = (
        db.query(VM)
        .options(joinedload(VM.nat_mappings), joinedload(VM.owner))
        .filter(VM.id == vm_id)
        .first()
    )
    if not vm:
        raise HTTPException(status_code=404, detail="虚拟机不存在")
    if vm.user_id != user.id and (user.role != "admin" or is_personal_api_key_auth(user)):
        raise HTTPException(status_code=403, detail="无权操作其他用户的虚拟机")
    return vm


async def _fetch_runtime(vm: VM) -> VmRuntimeStats | None:
    return await fetch_vm_runtime(vm)


@router.get("/os-templates", response_model=list[OsTemplateOut])
def list_os_templates(_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return db.query(OsTemplate).filter(OsTemplate.is_active.is_(True)).order_by(OsTemplate.id).all()


@router.get("/vms", response_model=list[VmOut])
async def list_my_vms(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    vms = (
        db.query(VM)
        .options(joinedload(VM.nat_mappings), joinedload(VM.owner))
        .filter(VM.user_id == user.id)
        .order_by(VM.id.desc())
        .all()
    )
    runtimes = await asyncio.gather(*[_fetch_runtime(vm) for vm in vms])
    include_pwd = not is_personal_api_key_auth(user)
    return [serialize_vm(vm, runtime=rt, include_password_meta=include_pwd) for vm, rt in zip(vms, runtimes)]


@router.post("/vms", response_model=VmActionAccepted, status_code=status.HTTP_202_ACCEPTED)
async def create_vm(
    payload: VmCreateRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    tpl = db.query(OsTemplate).filter(OsTemplate.code == payload.os_template_code, OsTemplate.is_active.is_(True)).first()
    if not tpl:
        raise HTTPException(status_code=400, detail=f"不支持的系统模板: {payload.os_template_code}")
    root_pwd = payload.root_password or generate_readable_password(14)
    try:
        vm, job = await initiate_create_vm(
            db,
            owner=user,
            name=payload.name,
            os_template=tpl,
            cores=payload.cores,
            memory_gb=payload.memory_gb,
            disk_gb=payload.disk_gb,
            root_password=root_pwd,
            actor_type="admin" if user.role == "admin" else "user",
            actor_id=user.username,
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    vm_full = _get_owned_vm(db, vm.id, user)
    return VmActionAccepted(
        vm=serialize_vm(vm_full, include_password_meta=not is_personal_api_key_auth(user)),
        job=JobOut.model_validate(job),
        root_password=root_pwd,
    )


@router.get("/vms/{vm_id}", response_model=VmOut)
async def get_vm_detail(vm_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    vm = _get_owned_vm(db, vm_id, user)
    rt = await _fetch_runtime(vm)
    return serialize_vm(vm, runtime=rt, include_password_meta=not is_personal_api_key_auth(user))


@router.post("/vms/{vm_id}/power")
async def vm_power(
    vm_id: int,
    payload: VmPowerRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    vm = _get_owned_vm(db, vm_id, user)
    if vm.status in {"creating", "reinstalling", "deleting"}:
        raise HTTPException(status_code=409, detail=f"虚拟机正在执行 {vm.status} 任务，暂无法执行电源操作")
    try:
        upid = await pve_client.power_action(vm.vmid, payload.action)
        await pve_client.wait_task(upid, timeout=90.0)
    except PveError as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    rt = await _fetch_runtime(vm)
    if rt and rt.pve_status in {"running", "stopped"}:
        vm.status = rt.pve_status
        db.commit()

    record_audit(
        db,
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action=f"vm.power.{payload.action}",
        target_type="vm",
        target_id=vm.id,
        detail={"vmid": vm.vmid},
        ip_address=client_ip_from_request(request),
    )
    return {
        "status": "ok",
        "action": payload.action,
        "vm": serialize_vm(vm, runtime=rt, include_password_meta=not is_personal_api_key_auth(user)),
    }


@router.post("/vms/{vm_id}/reinstall", response_model=VmActionAccepted, status_code=status.HTTP_202_ACCEPTED)
async def reinstall_vm(
    vm_id: int,
    request: Request,
    payload: VmReinstallRequest | None = Body(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    vm = _get_owned_vm(db, vm_id, user)
    req_body = payload or VmReinstallRequest()
    code = req_body.os_template_code or vm.os_template_code
    tpl = db.query(OsTemplate).filter(OsTemplate.code == code, OsTemplate.is_active.is_(True)).first()
    if not tpl:
        raise HTTPException(status_code=400, detail=f"不支持的系统模板: {code}")

    root_pwd = req_body.root_password or generate_readable_password(14)
    try:
        job = await initiate_reinstall_vm(
            db,
            vm=vm,
            owner_username=vm.owner.username if vm.owner else user.username,
            os_template=tpl,
            root_password=root_pwd,
            actor_type="admin" if user.role == "admin" else "user",
            actor_id=user.username,
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    vm_full = _get_owned_vm(db, vm.id, user)
    return VmActionAccepted(
        vm=serialize_vm(vm_full, include_password_meta=not is_personal_api_key_auth(user)),
        job=JobOut.model_validate(job),
        root_password=root_pwd,
    )


@router.post("/vms/{vm_id}/root-password", response_model=EncryptedSecretEnvelopeOut)
def get_my_vm_root_password(
    vm_id: int,
    payload: EncryptedSecretRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if is_personal_api_key_auth(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="个人 API Key 不允许读取托管密码，请在 Web 控制台查看",
        )
    vm = _get_owned_vm(db, vm_id, user)
    if not vm.root_password_enc:
        raise HTTPException(status_code=404, detail="该虚拟机暂无通过平台记录的 root 密码，可点击「重置 root 密码」后查看")
    try:
        plaintext = decrypt_managed_secret(vm.root_password_enc, aad=f"vm:{vm.id}")
        if not plaintext:
            raise HTTPException(status_code=404, detail="该虚拟机暂无通过平台记录的 root 密码，可点击「重置 root 密码」后查看")
        envelope = encrypt_secret_for_transit(
            plaintext,
            client_public_key_b64=payload.client_public_key,
            aad=f"vm:{vm.id}",
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    record_audit(
        db,
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action="vm.read_root_password",
        target_type="vm",
        target_id=vm.id,
        detail={"vmid": vm.vmid, "name": vm.name},
        ip_address=client_ip_from_request(request),
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return EncryptedSecretEnvelopeOut(**envelope)


@router.post("/vms/{vm_id}/reset-password")
async def reset_password(
    vm_id: int,
    request: Request,
    payload: VmResetPasswordRequest | None = Body(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    vm = _get_owned_vm(db, vm_id, user)
    req_body = payload or VmResetPasswordRequest()
    new_pwd = req_body.new_password or generate_readable_password(14)
    try:
        res = await reset_vm_root_password(
            db,
            vm=vm,
            new_password=new_pwd,
            actor_type="admin" if user.role == "admin" else "user",
            actor_id=user.username,
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {**res, "new_password": new_pwd}


@router.delete("/vms/{vm_id}")
async def delete_vm(
    vm_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    vm = _get_owned_vm(db, vm_id, user)
    try:
        return await delete_vm_and_cleanup(
            db,
            vm=vm,
            actor_type="admin" if user.role == "admin" else "user",
            actor_id=user.username,
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    if job.user_id != user.id and (user.role != "admin" or is_personal_api_key_auth(user)):
        raise HTTPException(status_code=403, detail="无权查看该任务")
    return JobOut.model_validate(job)

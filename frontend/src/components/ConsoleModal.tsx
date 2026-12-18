import React, { useEffect, useRef, useState } from 'react';
import { Monitor, Terminal as TerminalIcon, RefreshCw, Maximize2, Minimize2, X, Keyboard } from 'lucide-react';
import RFB from '@novnc/novnc';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import { api } from '../api/client';
import type { VmItem } from '../types';

interface Props {
  vm: VmItem;
  initialMode?: 'vnc' | 'term';
  onClose: () => void;
}

export const ConsoleModal: React.FC<Props> = ({ vm, initialMode = 'vnc', onClose }) => {
  const [mode, setMode] = useState<'vnc' | 'term'>(initialMode);
  const [status, setStatus] = useState<string>('正在获取控制台会话...');
  const [error, setError] = useState<string | null>(null);
  const [fullscreen, setFullscreen] = useState(false);
  const [connectSeq, setConnectSeq] = useState(0);

  const vncContainerRef = useRef<HTMLDivElement | null>(null);
  const rfbRef = useRef<any>(null);

  const termContainerRef = useRef<HTMLDivElement | null>(null);
  const termRef = useRef<Terminal | null>(null);
  const termWsRef = useRef<WebSocket | null>(null);
  const resizeHandlerRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    setStatus('正在建立控制台连接...');

    const cleanup = () => {
      if (resizeHandlerRef.current) {
        window.removeEventListener('resize', resizeHandlerRef.current);
        resizeHandlerRef.current = null;
      }
      if (rfbRef.current) {
        try {
          rfbRef.current.disconnect();
        } catch {}
        rfbRef.current = null;
      }
      if (termWsRef.current) {
        try {
          termWsRef.current.close();
        } catch {}
        termWsRef.current = null;
      }
      if (termRef.current) {
        try {
          termRef.current.dispose();
        } catch {}
        termRef.current = null;
      }
      if (vncContainerRef.current) vncContainerRef.current.innerHTML = '';
      if (termContainerRef.current) termContainerRef.current.innerHTML = '';
    };

    cleanup();

    (async () => {
      try {
        const ticket = await api.issueConsoleTicket(vm.id, mode);
        if (cancelled) return;
        const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const wsUrl = `${proto}//${window.location.host}${ticket.ws_path}`;

        if (mode === 'vnc') {
          if (!vncContainerRef.current) return;
          const rfb = new RFB(vncContainerRef.current, wsUrl, {
            credentials: { password: ticket.vnc_password || '' },
            wsProtocols: ['binary'],
          });
          rfb.scaleViewport = true;
          rfb.resizeSession = true;
          rfb.background = '#020617';
          rfb.addEventListener('connect', () => {
            if (!cancelled) setStatus('已连接 (noVNC 图形控制台)');
          });
          rfb.addEventListener('disconnect', (e: any) => {
            if (!cancelled) {
              setStatus(e?.detail?.clean ? '控制台已断开' : '连接中断，可点击重连');
            }
          });
          rfb.addEventListener('securityfailure', (e: any) => {
            if (!cancelled) setError(`VNC 认证失败: ${e?.detail?.reason || 'unknown'}`);
          });
          rfbRef.current = rfb;
        } else {
          if (!termContainerRef.current) return;
          const term = new Terminal({
            cursorBlink: true,
            fontSize: 14,
            fontFamily: 'Consolas, "Fira Code", Menlo, monospace',
            theme: {
              background: '#020617',
              foreground: '#e2e8f0',
              cursor: '#38bdf8',
            },
          });
          const fitAddon = new FitAddon();
          term.loadAddon(fitAddon);
          term.open(termContainerRef.current);
          fitAddon.fit();
          termRef.current = term;

          const ws = new WebSocket(wsUrl);
          ws.binaryType = 'arraybuffer';
          termWsRef.current = ws;

          ws.onopen = () => {
            if (cancelled) return;
            setStatus('已连接 (xterm.js 串口终端)');
            ws.send(JSON.stringify({ type: 'resize', cols: term.cols, rows: term.rows }));
            // Send a newline so login prompt renders immediately
            setTimeout(() => {
              if (ws.readyState === WebSocket.OPEN) {
                ws.send(JSON.stringify({ type: 'input', data: '\r' }));
              }
            }, 300);
          };

          ws.onmessage = (ev) => {
            if (ev.data instanceof ArrayBuffer) {
              term.write(new Uint8Array(ev.data));
            } else {
              term.write(String(ev.data));
            }
          };

          ws.onclose = () => {
            if (!cancelled) setStatus('终端已断开，可点击重连');
          };

          ws.onerror = () => {
            if (!cancelled) setError('串口终端 WebSocket 连接错误');
          };

          term.onData((data) => {
            if (ws.readyState === WebSocket.OPEN) {
              ws.send(JSON.stringify({ type: 'input', data }));
            }
          });

          const onResize = () => {
            fitAddon.fit();
            if (ws.readyState === WebSocket.OPEN) {
              ws.send(JSON.stringify({ type: 'resize', cols: term.cols, rows: term.rows }));
            }
          };
          resizeHandlerRef.current = onResize;
          window.addEventListener('resize', onResize);
        }
      } catch (err: any) {
        if (!cancelled) {
          setError(err.message || '连接控制台失败');
          setStatus('连接失败');
        }
      }
    })();

    return () => {
      cancelled = true;
      cleanup();
    };
  }, [vm.id, mode, connectSeq]);

  const sendCtrlAltDel = () => {
    try {
      rfbRef.current?.sendCtrlAltDel();
    } catch {}
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm p-3">
      <div
        className={`flex flex-col bg-slate-900 border border-slate-700 rounded-xl shadow-2xl overflow-hidden transition-all ${
          fullscreen ? 'w-full h-full' : 'w-[94vw] max-w-6xl h-[86vh]'
        }`}
      >
        {/* Top bar */}
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 bg-slate-950 border-b border-slate-800">
          <div className="flex items-center gap-3">
            <span className="font-semibold text-white">
              {vm.name} <span className="text-slate-400 text-xs font-mono">VMID {vm.vmid} · {vm.lan_ip}</span>
            </span>
            <div className="flex items-center bg-slate-800 rounded-lg p-0.5 text-xs">
              <button
                onClick={() => setMode('vnc')}
                className={`flex items-center gap-1.5 px-2.5 py-1 rounded-md transition ${
                  mode === 'vnc' ? 'bg-indigo-600 text-white' : 'text-slate-300 hover:text-white'
                }`}
              >
                <Monitor className="w-3.5 h-3.5" /> 图形控制台 (noVNC)
              </button>
              <button
                onClick={() => setMode('term')}
                className={`flex items-center gap-1.5 px-2.5 py-1 rounded-md transition ${
                  mode === 'term' ? 'bg-indigo-600 text-white' : 'text-slate-300 hover:text-white'
                }`}
              >
                <TerminalIcon className="w-3.5 h-3.5" /> 串口终端 (xterm.js)
              </button>
            </div>
            <span className="text-xs text-emerald-400">{status}</span>
          </div>

          <div className="flex items-center gap-2">
            {mode === 'vnc' && (
              <button
                onClick={sendCtrlAltDel}
                className="flex items-center gap-1 px-2.5 py-1 text-xs rounded-md bg-slate-800 hover:bg-slate-700 text-slate-200"
                title="发送 Ctrl+Alt+Del"
              >
                <Keyboard className="w-3.5 h-3.5" /> Ctrl+Alt+Del
              </button>
            )}
            <button
              onClick={() => setConnectSeq((n) => n + 1)}
              className="flex items-center gap-1 px-2.5 py-1 text-xs rounded-md bg-slate-800 hover:bg-slate-700 text-slate-200"
            >
              <RefreshCw className="w-3.5 h-3.5" /> 重连
            </button>
            <button
              onClick={() => setFullscreen((f) => !f)}
              className="p-1.5 rounded-md bg-slate-800 hover:bg-slate-700 text-slate-200"
              title="切换全屏"
            >
              {fullscreen ? <Minimize2 className="w-4 h-4" /> : <Maximize2 className="w-4 h-4" />}
            </button>
            <button
              onClick={onClose}
              className="p-1.5 rounded-md bg-slate-800 hover:bg-rose-600 text-slate-200"
              title="关闭"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {error && (
          <div className="px-4 py-2 bg-rose-950/80 border-b border-rose-800 text-rose-200 text-sm">
            {error}
          </div>
        )}

        {/* Viewport */}
        <div className="relative flex-1 bg-slate-950 overflow-hidden">
          <div
            ref={vncContainerRef}
            className={`w-full h-full ${mode === 'vnc' ? 'block' : 'hidden'}`}
          />
          <div
            ref={termContainerRef}
            className={`w-full h-full p-2 ${mode === 'term' ? 'block' : 'hidden'}`}
          />
        </div>
      </div>
    </div>
  );
};

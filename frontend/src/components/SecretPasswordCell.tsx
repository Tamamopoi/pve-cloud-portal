import React, { useEffect, useRef, useState } from 'react';
import { Check, Copy, Eye, EyeOff, Loader2 } from 'lucide-react';
import { copyToClipboard } from '../utils/clipboard';
import { decryptSecretEnvelope, generateEphemeralX25519, type EncryptedSecretEnvelope } from '../utils/secretCrypto';

interface Props {
  hasPassword?: boolean;
  aad: string;
  fetchEncrypted: (clientPublicKeyB64: string) => Promise<EncryptedSecretEnvelope>;
  refreshKey: number;
  emptyText?: string;
  onError?: (msg: string) => void;
}

export const SecretPasswordCell: React.FC<Props> = ({
  hasPassword,
  aad,
  fetchEncrypted,
  refreshKey,
  emptyText = '-',
  onError,
}) => {
  const secretRef = useRef<string | null>(null);
  const [revealed, setRevealed] = useState(false);
  const [revealedText, setRevealedText] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [copied, setCopied] = useState(false);
  const [retryCopyHint, setRetryCopyHint] = useState(false);

  useEffect(() => {
    secretRef.current = null;
    setRevealed(false);
    setRevealedText(null);
    setCopied(false);
    setRetryCopyHint(false);
    return () => {
      secretRef.current = null;
    };
  }, [refreshKey, aad]);

  if (!hasPassword) {
    return <span className="text-slate-500 text-xs">{emptyText}</span>;
  }

  const resolveSecret = async (): Promise<string> => {
    if (secretRef.current !== null) {
      return secretRef.current;
    }
    const kp = generateEphemeralX25519();
    try {
      const env = await fetchEncrypted(kp.publicKeyB64);
      const plaintext = decryptSecretEnvelope(env, kp.privateKey, kp.publicKeyB64, aad);
      secretRef.current = plaintext;
      return plaintext;
    } finally {
      kp.privateKey.fill(0);
    }
  };

  const handleCopy = async () => {
    if (loading) return;
    setRetryCopyHint(false);
    if (secretRef.current !== null) {
      const ok = await copyToClipboard(secretRef.current);
      if (ok) {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      } else {
        onError?.('浏览器拦截了自动复制，请先点击查看图标后手动复制');
      }
      return;
    }
    setLoading(true);
    try {
      const secret = await resolveSecret();
      const ok = await copyToClipboard(secret);
      if (ok) {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      } else {
        setRetryCopyHint(true);
        setTimeout(() => setRetryCopyHint(false), 3000);
      }
    } catch (e: any) {
      onError?.(e?.message || '获取加密密码失败');
    } finally {
      setLoading(false);
    }
  };

  const handleToggleReveal = async () => {
    if (loading) return;
    if (revealed) {
      setRevealed(false);
      setRevealedText(null);
      return;
    }
    if (secretRef.current !== null) {
      setRevealedText(secretRef.current);
      setRevealed(true);
      return;
    }
    setLoading(true);
    try {
      const secret = await resolveSecret();
      setRevealedText(secret);
      setRevealed(true);
    } catch (e: any) {
      onError?.(e?.message || '获取加密密码失败');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="inline-flex items-center gap-1.5">
      <button
        type="button"
        onClick={handleCopy}
        disabled={loading}
        title="点击复制密码"
        className="inline-flex items-center gap-1.5 px-2 py-1 rounded bg-slate-950/80 border border-slate-800 hover:border-indigo-500/60 hover:bg-slate-900 transition text-xs font-mono cursor-pointer disabled:opacity-60"
      >
        {revealed && revealedText !== null ? (
          <span className="text-amber-200 select-all">{revealedText}</span>
        ) : (
          <span className="text-slate-300 tracking-widest">••••••••••••</span>
        )}
        {loading ? (
          <Loader2 className="w-3.5 h-3.5 text-indigo-400 animate-spin shrink-0" />
        ) : copied ? (
          <span className="inline-flex items-center gap-0.5 text-emerald-400 text-[11px] shrink-0">
            <Check className="w-3.5 h-3.5" /> 已复制
          </span>
        ) : retryCopyHint ? (
          <span className="text-amber-300 text-[11px] shrink-0">再点复制</span>
        ) : (
          <Copy className="w-3 h-3 text-slate-500 shrink-0" />
        )}
      </button>
      <button
        type="button"
        onClick={handleToggleReveal}
        disabled={loading}
        title={revealed ? '隐藏密码' : '查看密码'}
        className="p-1 rounded text-slate-400 hover:text-white hover:bg-slate-800 transition disabled:opacity-50"
      >
        {revealed ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
      </button>
    </div>
  );
};

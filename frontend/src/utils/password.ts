export const PASSWORD_POLICY_HINT =
  '至少 8 位，需包含大写字母、小写字母、数字、特殊符号中的至少 3 种（不含空格或中文）';

const UPPER = 'ABCDEFGHJKLMNPQRSTUVWXYZ';
const LOWER = 'abcdefghijkmnopqrstuvwxyz';
const DIGITS = '23456789';
const SPECIAL = '!#%^&*-_=+';
const ALL = UPPER + LOWER + DIGITS + SPECIAL;

export function validateStrongPassword(pwd: string): string | null {
  if (!pwd || pwd.length < 8 || pwd.length > 128) {
    return PASSWORD_POLICY_HINT;
  }
  for (let i = 0; i < pwd.length; i++) {
    const code = pwd.charCodeAt(i);
    if (code < 33 || code > 126) {
      return '密码仅允许可见英文、数字与常用符号，不能包含空格或中文';
    }
  }
  let classes = 0;
  if (/[A-Z]/.test(pwd)) classes++;
  if (/[a-z]/.test(pwd)) classes++;
  if (/[0-9]/.test(pwd)) classes++;
  if (/[^A-Za-z0-9]/.test(pwd)) classes++;
  if (classes < 3) {
    return PASSWORD_POLICY_HINT;
  }
  return null;
}

export function generateStrongPassword(len = 14): string {
  const n = Math.max(len, 10);
  const randIdx = (max: number) => {
    const arr = new Uint32Array(1);
    crypto.getRandomValues(arr);
    return arr[0] % max;
  };
  const chars = [
    UPPER[randIdx(UPPER.length)],
    LOWER[randIdx(LOWER.length)],
    DIGITS[randIdx(DIGITS.length)],
    SPECIAL[randIdx(SPECIAL.length)],
  ];
  for (let i = 4; i < n; i++) {
    chars.push(ALL[randIdx(ALL.length)]);
  }
  for (let i = chars.length - 1; i > 0; i--) {
    const j = randIdx(i + 1);
    const tmp = chars[i];
    chars[i] = chars[j];
    chars[j] = tmp;
  }
  return chars.join('');
}

export function formatSizeMb(mb: number): string {
  if (mb >= 1024) {
    const g = mb / 1024;
    return Number.isInteger(g) ? `${g}G` : `${g.toFixed(2).replace(/\.?0+$/, '')}G`;
  }
  return `${mb}M`;
}

export function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let idx = 0;
  let val = bytes;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val >= 100 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`;
}

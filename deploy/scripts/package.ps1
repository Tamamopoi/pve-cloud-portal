<#
.SYNOPSIS
    在 Windows 开发机上将本项目打包为可直接上传至 Portal 虚拟机 (VM 203) 的发布包 pve-portal-release-<版本>.tar.gz
    （自动构建 frontend/dist，自动剔除 node_modules、__pycache__、.git、.env 等文件，并统一转换脚本为 LF 换行符）
#>
param(
    [string]$Version = (Get-Date -Format 'yyyyMMdd')
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$OutFile = Join-Path $ProjectRoot "pve-portal-release-$Version.tar.gz"

Write-Host "[1/2] 构建前端生产包..."
Push-Location (Join-Path $ProjectRoot 'frontend')
try {
    npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw "frontend build failed" }
} finally {
    Pop-Location
}

Write-Host "[2/2] 生成发布包 $OutFile (自动将 .sh/.py 转为 LF 换行符)..."
python -c @"
import io, os, tarfile
root = r'$ProjectRoot'
out = r'$OutFile'
include_paths = ['README.md', 'backend', 'frontend/dist', 'frontend/package.json', 'frontend/package-lock.json', 'deploy', 'docs', 'skills']
skip_dirs = {'.git', 'node_modules', '__pycache__', '.venv'}
skip_files = {'.env', 'quickstart.conf'}

with tarfile.open(out, 'w:gz') as tf:
    for rel in include_paths:
        full = os.path.join(root, rel.replace('/', os.sep))
        if os.path.isfile(full):
            raw = open(full, 'rb').read()
            if rel.endswith(('.sh', '.py', '.md', '.conf', '.example')):
                raw = raw.replace(b'\r\n', b'\n')
            ti = tarfile.TarInfo(name=rel)
            ti.size = len(raw)
            ti.mode = 0o755 if rel.endswith('.sh') else 0o644
            tf.addfile(ti, io.BytesIO(raw))
        elif os.path.isdir(full):
            for dp, dn, fn in os.walk(full):
                dn[:] = [d for d in dn if d not in skip_dirs]
                for f in fn:
                    if f in skip_files or f.endswith('.pyc'):
                        continue
                    p = os.path.join(dp, f)
                    arc = os.path.relpath(p, root).replace(os.sep, '/')
                    raw = open(p, 'rb').read()
                    if arc.endswith(('.sh', '.py', '.md', '.conf', '.example', '.service')):
                        raw = raw.replace(b'\r\n', b'\n')
                    ti = tarfile.TarInfo(name=arc)
                    ti.size = len(raw)
                    ti.mode = 0o755 if arc.endswith(('.sh', 'dbaas-agent.py')) else 0o644
                    tf.addfile(ti, io.BytesIO(raw))
print('Done:', out, f'{os.path.getsize(out)/1024:.1f} KB')
"@

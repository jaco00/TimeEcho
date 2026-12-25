# TimeEcho Windows 手动服务控制
# 用法：
#   server.bat            -> 启动；若已在运行则重启
#   server.bat start      -> 同上
#   server.bat stop       -> 停止
#   server.bat restart    -> 重启
#   server.bat status     -> 查看状态
param([ValidateSet('', 'start', 'stop', 'restart', 'status')][string]$Action = '')

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$configPath = Join-Path $root 'config.json'
$logPath = Join-Path $root 'serve.log'

# 端口取 config.json 的 server.port，缺省 50002（与 config.json 一致）
$port = 50002
if (Test-Path -LiteralPath $configPath) {
    try {
        $cfg = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($cfg.server.port) { $port = [int]$cfg.server.port }
    } catch {}
}

function Get-ServePid {
    # 按端口找 LISTENING 的 PID，再核对命令行确实是 serve.py，避免误杀其他 python
    $conns = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) {
        $procId = [int]$c.OwningProcess
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue
        if ($p -and $p.CommandLine -match 'serve\.py') { return $procId }
    }
    return $null
}

function Stop-Serve {
    $srvPid = Get-ServePid
    if (-not $srvPid) {
        Write-Host '  未在运行'
        return $false
    }
    Stop-Process -Id $srvPid -Force -ErrorAction SilentlyContinue
    # 等端口释放
    for ($i = 0; $i -lt 20 -and (Get-ServePid); $i++) { Start-Sleep -Milliseconds 200 }
    Write-Host "  已停止 PID=$srvPid"
    return $true
}

function Start-Serve {
    $srvPid = Get-ServePid
    if ($srvPid) {
        Write-Host "  已在运行 PID=$srvPid"
        return
    }
    # 用 python.exe（控制台版）而非 pythonw.exe：pythonw 没有 stdout，重定向到 serve.log 会全空
    $py = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
    if (-not $py) { $py = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source }
    if (-not $py) { Write-Host '  [错误] 找不到 pythonw.exe / python.exe'; return }

    $script = Join-Path $root 'serve.py'
    $cmd = '/c ""{0}" -u "{1}" --port {2} >> "{3}" 2>&1"' -f $py, $script, $port, $logPath
    Start-Process -FilePath $env:ComSpec -ArgumentList $cmd `
        -WorkingDirectory $root -WindowStyle Hidden | Out-Null

    $srvPid = $null
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 250
        $srvPid = Get-ServePid
        if ($srvPid) { break }
    }
    if ($srvPid) {
        Write-Host "  已启动 PID=$srvPid  端口=$port"
        Write-Host "  首页 http://localhost:$port/"
        Write-Host "  日志 $logPath"
    } else {
        Write-Host "  [错误] 启动失败，请查看 $logPath"
        if (Test-Path -LiteralPath $logPath) {
            Get-Content -LiteralPath $logPath -Tail 15
        }
    }
}

switch ($Action) {
    'stop' {
        Write-Host '停止 TimeEcho 服务...'
        Stop-Serve | Out-Null
    }
    'restart' {
        Write-Host '重启 TimeEcho 服务...'
        Stop-Serve | Out-Null
        Start-Sleep -Milliseconds 600
        Start-Serve
    }
    'status' {
        $srvPid = Get-ServePid
        if ($srvPid) { Write-Host "运行中 PID=$srvPid  端口=$port" }
        else { Write-Host "未在运行（端口 $port）" }
    }
    default {
        # 无参数 / start：未运行则启动，已运行则重启
        if (Get-ServePid) {
            Write-Host 'TimeEcho 已在运行，执行重启...'
            Stop-Serve | Out-Null
            Start-Sleep -Milliseconds 600
        } else {
            Write-Host '启动 TimeEcho 服务...'
        }
        Start-Serve
    }
}

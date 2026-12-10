@echo off
setlocal EnableExtensions
chcp 65001 >nul

REM CodeHive Windows 一键启动：Postgres（可选 Docker）+ 后端（uvicorn）+ 前端（Vite）。
REM 支持直接双击运行，或在终端执行：
REM   scripts\start-all.bat              缺依赖时自动安装，启动并打开浏览器
REM   scripts\start-all.bat --no-open    不自动打开浏览器
REM   scripts\start-all.bat --install    强制 uv sync + npm install
REM   scripts\start-all.bat --no-docker  复用已有数据库，不启动 Docker Postgres
REM   scripts\start-all.bat --stop       停止后台运行的后端与前端进程
REM   scripts\start-all.bat --no-pause   结束或出错时不暂停等待按键

for %%I in ("%~dp0..") do set "ROOT=%%~fI"
cd /d "%ROOT%" || goto :fail

set "LOG_DIR=%ROOT%\.dev"
if not defined BACKEND_PORT set "BACKEND_PORT=8000"
if not defined FRONTEND_PORT set "FRONTEND_PORT=5173"
set "BACKEND_URL=http://127.0.0.1:%BACKEND_PORT%"
set "FRONTEND_URL=http://127.0.0.1:%FRONTEND_PORT%"
set "HEALTH_URL=%BACKEND_URL%/api/health"

set "USE_DOCKER=1"
set "FORCE_INSTALL=0"
set "OPEN_BROWSER=1"
set "DO_STOP=0"
set "NO_PAUSE=0"

:parse_args
if "%~1"=="" goto :args_done
if /I "%~1"=="--install" (
  set "FORCE_INSTALL=1"
  shift
  goto :parse_args
)
if /I "%~1"=="--no-docker" (
  set "USE_DOCKER=0"
  shift
  goto :parse_args
)
if /I "%~1"=="--no-open" (
  set "OPEN_BROWSER=0"
  shift
  goto :parse_args
)
if /I "%~1"=="--open" (
  set "OPEN_BROWSER=1"
  shift
  goto :parse_args
)
if /I "%~1"=="--stop" (
  set "DO_STOP=1"
  shift
  goto :parse_args
)
if /I "%~1"=="--no-pause" (
  set "NO_PAUSE=1"
  shift
  goto :parse_args
)
if /I "%~1"=="-h" goto :show_help
if /I "%~1"=="--help" goto :show_help

echo [dev][error] 未知参数：%~1
echo.
call :print_usage
set "EXIT_CODE=2"
goto :end_with_pause

:show_help
call :print_usage
set "EXIT_CODE=0"
goto :done_no_pause

:args_done
if "%DO_STOP%"=="1" goto :stop_all

if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"

REM 0. .env 初始化
if not exist "%ROOT%\.env" (
  if not exist "%ROOT%\.env.example" (
    echo [dev][error] 缺少 .env 与 .env.example
    set "EXIT_CODE=1"
    goto :end_with_pause
  )
  copy /Y "%ROOT%\.env.example" "%ROOT%\.env" >nul
  echo [dev] 已从 .env.example 创建 .env（可按需修改 DATABASE_URL / LLM_*）
)

REM 1. 后端依赖
call :find_venv_python
set "NEED_UV_SYNC=0"
if not defined PYTHON set "NEED_UV_SYNC=1"
if "%FORCE_INSTALL%"=="1" set "NEED_UV_SYNC=1"
if "%NEED_UV_SYNC%"=="1" (
  where uv >nul 2>&1
  if errorlevel 1 (
    echo [dev][error] 未找到 backend\.venv，且未安装 uv。请先安装 uv：https://docs.astral.sh/uv/
    set "EXIT_CODE=1"
    goto :end_with_pause
  )
  echo [dev] 同步后端依赖（uv sync）
  pushd "%ROOT%\backend"
  uv sync
  set "UV_ERR=%ERRORLEVEL%"
  popd
  if not "%UV_ERR%"=="0" (
    echo [dev][error] uv sync 失败
    set "EXIT_CODE=1"
    goto :end_with_pause
  )
  call :find_venv_python
)
if not defined PYTHON (
  echo [dev][error] 后端虚拟环境不可用（backend\.venv）
  set "EXIT_CODE=1"
  goto :end_with_pause
)

REM 2. 前端依赖
set "NEED_NPM_INSTALL=0"
if "%FORCE_INSTALL%"=="1" set "NEED_NPM_INSTALL=1"
if not exist "%ROOT%\frontend\node_modules" set "NEED_NPM_INSTALL=1"
if "%NEED_NPM_INSTALL%"=="1" (
  where npm >nul 2>&1
  if errorlevel 1 (
    echo [dev][error] 未找到 npm，请安装 Node.js 20+
    set "EXIT_CODE=1"
    goto :end_with_pause
  )
  echo [dev] 安装前端依赖（npm install）
  pushd "%ROOT%\frontend"
  call npm install --no-audit --no-fund
  set "NPM_ERR=%ERRORLEVEL%"
  popd
  if not "%NPM_ERR%"=="0" (
    echo [dev][error] npm install 失败
    set "EXIT_CODE=1"
    goto :end_with_pause
  )
)

REM 3. Docker Postgres
if "%USE_DOCKER%"=="1" (
  where docker >nul 2>&1
  if errorlevel 1 (
    echo [dev][warn] 未检测到 docker 命令，跳过 Postgres；请确认 .env 的 DATABASE_URL 指向可用数据库
  ) else (
    docker info >nul 2>&1
    if errorlevel 1 (
      echo [dev][warn] Docker 未运行，跳过 Postgres；请确认 .env 的 DATABASE_URL 指向可用数据库
    ) else (
      echo [dev] 启动 Postgres（docker compose）
      docker compose up -d postgres
      if errorlevel 1 (
        echo [dev][error] docker compose 启动 Postgres 失败
        set "EXIT_CODE=1"
        goto :end_with_pause
      )
      call :wait_postgres
    )
  )
)

REM 4. 后端（Windows 默认关闭 --reload 以使用 ProactorEventLoop 支持异步子进程）
call :check_url "%HEALTH_URL%" 1
if not errorlevel 1 (
  echo [dev] 后端已在 %BACKEND_URL% 运行，复用
  goto :start_frontend
)
call :check_url "%HEALTH_URL%" 0
if not errorlevel 1 (
  echo [dev][error] 检测到 %BACKEND_URL% 已有后端在运行，但数据库连接未就绪（database != up）。请先执行 scripts\start-all.bat --stop 或检查 Postgres。
  set "EXIT_CODE=1"
  goto :end_with_pause
)
call :port_in_use %BACKEND_PORT%
if not errorlevel 1 (
  echo [dev][error] 端口 %BACKEND_PORT% 已被其他进程占用，请释放端口或通过 BACKEND_PORT 指定其他端口。
  set "EXIT_CODE=1"
  goto :end_with_pause
)

set "CH_RELOAD=0"
if "%BACKEND_RELOAD%"=="1" set "CH_RELOAD=1"
echo [dev] 启动后端：%BACKEND_URL%
set "CH_WORKDIR=%ROOT%\backend"
set "CH_EXE=%PYTHON%"
set "CH_OUT_LOG=%LOG_DIR%\backend.log"
set "CH_ERR_LOG=%LOG_DIR%\backend.err.log"
set "CH_PID_FILE=%LOG_DIR%\backend.pid"
powershell -NoProfile -Command "$argList = @('-m', 'uvicorn', 'app.main:app'); if ($env:CH_RELOAD -eq '1') { $argList += '--reload' }; $argList += @('--host', '127.0.0.1', '--port', $env:BACKEND_PORT); $p = Start-Process -FilePath $env:CH_EXE -WorkingDirectory $env:CH_WORKDIR -WindowStyle Hidden -PassThru -RedirectStandardOutput $env:CH_OUT_LOG -RedirectStandardError $env:CH_ERR_LOG -ArgumentList $argList; Set-Content -Path $env:CH_PID_FILE -Value $p.Id -Encoding Ascii"
if errorlevel 1 (
  echo [dev][error] 启动后端进程失败
  set "EXIT_CODE=1"
  goto :end_with_pause
)
call :wait_for_url "后端" "%HEALTH_URL%" 1 180 "%LOG_DIR%\backend.pid" "%LOG_DIR%\backend.err.log"
if errorlevel 1 (
  set "EXIT_CODE=1"
  goto :end_with_pause
)
echo [dev] 后端就绪：%HEALTH_URL%

:start_frontend
REM 5. 前端
call :check_url "%FRONTEND_URL%/" 0
if not errorlevel 1 (
  echo [dev] 前端已在 %FRONTEND_URL% 运行，复用
  goto :all_ready
)
call :port_in_use %FRONTEND_PORT%
if not errorlevel 1 (
  echo [dev][error] 端口 %FRONTEND_PORT% 已被其他进程占用，请释放端口或通过 FRONTEND_PORT 指定其他端口。
  set "EXIT_CODE=1"
  goto :end_with_pause
)
where npm >nul 2>&1
if errorlevel 1 (
  echo [dev][error] 未找到 npm，请安装 Node.js 20+
  set "EXIT_CODE=1"
  goto :end_with_pause
)
echo [dev] 启动前端：%FRONTEND_URL%
set "VITE_BACKEND_URL=%BACKEND_URL%"
set "CH_WORKDIR=%ROOT%\frontend"
set "CH_OUT_LOG=%LOG_DIR%\frontend.log"
set "CH_ERR_LOG=%LOG_DIR%\frontend.err.log"
set "CH_PID_FILE=%LOG_DIR%\frontend.pid"
powershell -NoProfile -Command "$p = Start-Process -FilePath 'cmd.exe' -WorkingDirectory $env:CH_WORKDIR -WindowStyle Hidden -PassThru -RedirectStandardOutput $env:CH_OUT_LOG -RedirectStandardError $env:CH_ERR_LOG -ArgumentList @('/c', 'npm', 'run', 'dev', '--', '--host', '127.0.0.1', '--port', $env:FRONTEND_PORT, '--strictPort'); Set-Content -Path $env:CH_PID_FILE -Value $p.Id -Encoding Ascii"
if errorlevel 1 (
  echo [dev][error] 启动前端进程失败
  set "EXIT_CODE=1"
  goto :end_with_pause
)
call :wait_for_url "前端" "%FRONTEND_URL%/" 0 120 "%LOG_DIR%\frontend.pid" "%LOG_DIR%\frontend.log"
if errorlevel 1 (
  set "EXIT_CODE=1"
  goto :end_with_pause
)
echo [dev] 前端就绪：%FRONTEND_URL%

:all_ready
echo.
echo [dev] 全部服务已就绪（已在后台运行，关闭本窗口不会停止服务）
echo   前端  %FRONTEND_URL%
echo   后端  %HEALTH_URL%
echo   日志  %LOG_DIR%
echo   停止  scripts\start-all.bat --stop
echo.

if "%OPEN_BROWSER%"=="1" (
  start "" "%FRONTEND_URL%"
)

set "EXIT_CODE=0"
goto :end_with_pause

REM =====================================================================
REM 子程序定义
REM =====================================================================

:print_usage
echo CodeHive Windows 一键启动
echo.
echo 用法：scripts\start-all.bat [选项]
echo.
echo   --install     强制同步后端依赖（uv sync）并安装前端依赖（npm install）
echo   --no-docker   不启动 Postgres 容器，使用 .env 中已有的 DATABASE_URL
echo   --no-open     就绪后不自动打开浏览器
echo   --stop        停止后台运行的后端与前端服务
echo   --no-pause    结束或出错时不等待按键
echo   -h, --help    显示本帮助
echo.
echo 环境变量：
echo   BACKEND_PORT   后端端口，默认 8000
echo   FRONTEND_PORT  前端端口，默认 5173
echo   BACKEND_RELOAD 设为 1 可强制开启 uvicorn --reload（默认关闭以支持异步子进程）
exit /b 0

:find_venv_python
set "PYTHON="
if exist "%ROOT%\backend\.venv\Scripts\python.exe" (
  set "PYTHON=%ROOT%\backend\.venv\Scripts\python.exe"
) else if exist "%ROOT%\backend\.venv\bin\python.exe" (
  set "PYTHON=%ROOT%\backend\.venv\bin\python.exe"
)
exit /b 0

:port_in_use
"%PYTHON%" -c "import socket,sys; s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),0.5); s.close()" "%~1" >nul 2>&1
exit /b %ERRORLEVEL%

:check_url
"%PYTHON%" -c "import json,sys,urllib.request; o=urllib.request.build_opener(urllib.request.ProxyHandler({})); r=o.open(sys.argv[1],timeout=2); d=r.read(); sys.exit(0 if (r.status<400 and (sys.argv[2]!='1' or json.loads(d).get('database')=='up')) else 1)" "%~1" "%~2" >nul 2>&1
exit /b %ERRORLEVEL%

:sleep_1s
timeout /t 1 /nobreak >nul 2>&1
if errorlevel 1 ping -n 2 127.0.0.1 >nul
exit /b 0

:wait_postgres
set /a PG_TRY=0
:wait_pg_loop
set /a PG_TRY+=1
docker compose exec -T postgres pg_isready -U codehive -d codehive >nul 2>&1
if not errorlevel 1 (
  echo [dev] Postgres 就绪（127.0.0.1:5433）
  exit /b 0
)
if %PG_TRY% GEQ 60 (
  echo [dev][warn] Postgres 60s 内未就绪，继续尝试启动后端
  exit /b 0
)
call :sleep_1s
goto :wait_pg_loop

:wait_for_url
set "W_LABEL=%~1"
set "W_URL=%~2"
set "W_NEED_DB=%~3"
set "W_TIMEOUT=%~4"
set "W_PID_FILE=%~5"
set "W_LOG_FILE=%~6"
set /a W_TRY=0
:wait_url_loop
call :check_url "%W_URL%" "%W_NEED_DB%"
if not errorlevel 1 exit /b 0
set /a W_TRY+=1
if exist "%W_PID_FILE%" (
  set "W_PID="
  set /p W_PID=<"%W_PID_FILE%"
  if defined W_PID (
    powershell -NoProfile -Command "if (-not (Get-Process -Id $env:W_PID -ErrorAction SilentlyContinue)) { exit 1 }" >nul 2>&1
    if errorlevel 1 (
      echo [dev][warn] %W_LABEL% 进程已提前退出（pid=%W_PID%）
      goto :wait_url_fail
    )
  )
)
if %W_TRY% GEQ %W_TIMEOUT% (
  echo [dev][warn] %W_LABEL% 在 %W_TIMEOUT%s 内未就绪
  goto :wait_url_fail
)
call :sleep_1s
goto :wait_url_loop

:wait_url_fail
if exist "%W_LOG_FILE%" (
  echo [dev][warn] %W_LABEL% 最后 40 行日志：
  powershell -NoProfile -Command "Get-Content -Path $env:W_LOG_FILE -Tail 40 -ErrorAction SilentlyContinue"
)
echo [dev][error] %W_LABEL% 启动失败
exit /b 1

:stop_all
echo [dev] 正在停止 CodeHive 后端（:%BACKEND_PORT%）与前端（:%FRONTEND_PORT%）...
if exist "%LOG_DIR%\backend.pid" (
  set "STOP_BPID="
  set /p STOP_BPID=<"%LOG_DIR%\backend.pid"
  if defined STOP_BPID taskkill /PID %STOP_BPID% /T /F >nul 2>&1
  del /Q "%LOG_DIR%\backend.pid" >nul 2>&1
)
if exist "%LOG_DIR%\frontend.pid" (
  set "STOP_FPID="
  set /p STOP_FPID=<"%LOG_DIR%\frontend.pid"
  if defined STOP_FPID taskkill /PID %STOP_FPID% /T /F >nul 2>&1
  del /Q "%LOG_DIR%\frontend.pid" >nul 2>&1
)
set "CH_PORTS=%BACKEND_PORT%,%FRONTEND_PORT%"
powershell -NoProfile -Command "$ports = $env:CH_PORTS -split ',' | ForEach-Object { [int]$_ }; $pids = Get-NetTCPConnection -LocalPort $ports -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique; foreach ($procId in $pids) { taskkill.exe /PID $procId /T /F 2>$null | Out-Null }"
echo [dev] 已停止前后端监听进程
set "EXIT_CODE=0"
goto :end_with_pause

:fail
set "EXIT_CODE=1"

:end_with_pause
if "%NO_PAUSE%"=="1" goto :done_no_pause
echo.
pause

:done_no_pause
exit /b %EXIT_CODE%

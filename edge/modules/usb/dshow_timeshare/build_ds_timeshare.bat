@echo off
setlocal
cd /d "%~dp0"
call "D:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat" >nul 2>&1
cl /nologo /utf-8 /EHsc /MT /Fe:"ds_timeshare_server.exe" "ds_timeshare_server.cpp" strmiids.lib ole32.lib oleaut32.lib

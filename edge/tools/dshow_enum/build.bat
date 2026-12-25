@echo off
rem Build DirectShow device enum tool with static CRT to avoid VC runtime dependency on target
call "D:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat" >nul 2>&1
cl /nologo /EHsc /MT /Fe:"%~dp0enum_dshow.exe" "%~dp0enum_dshow.cpp" strmiids.lib ole32.lib oleaut32.lib
if "%ERRORLEVEL%"=="0" "%~dp0enum_dshow.exe"

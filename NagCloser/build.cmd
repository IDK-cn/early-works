@echo off
setlocal
set CSC=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe
if not exist "%CSC%" set CSC=%SystemRoot%\Microsoft.NET\Framework\v4.0.30319\csc.exe
if not exist "%CSC%" (
    echo [ERROR] .NET Framework 4.x csc.exe not found.
    exit /b 1
)
"%CSC%" /nologo /target:winexe /optimize+ /out:"%~dp0NagCloser.exe" "%~dp0NagCloser.cs"
if errorlevel 1 exit /b 1
echo [OK] Built: %~dp0NagCloser.exe

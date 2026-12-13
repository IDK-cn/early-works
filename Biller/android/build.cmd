@echo off
setlocal
REM Configure JAVA_HOME and ANDROID_SDK_ROOT (or place sdk/ under android-build/)
if "%ANDROID_SDK_ROOT%"=="" set ANDROID_SDK_ROOT=%ANDROID_HOME%
if "%ANDROID_SDK_ROOT%"=="" (
  echo [ERROR] Please set ANDROID_SDK_ROOT to your Android SDK path.
  exit /b 1
)
if "%JAVA_HOME%"=="" (
  echo [ERROR] Please set JAVA_HOME to your JDK path.
  exit /b 1
)

set BT=%ANDROID_SDK_ROOT%\build-tools\34.0.0
set PLAT=%ANDROID_SDK_ROOT%\platforms\android-34\android.jar
set SRC=%~dp0
set OUT=%~dp0..
if "%KEYSTORE_PASS%"=="" set KEYSTORE_PASS=changeit

set PATH=%JAVA_HOME%\bin;%PATH%
cd /d "%SRC%"

if not exist obj mkdir obj
if not exist out mkdir out

echo [1/6] aapt2 compile & link...
"%BT%\aapt2.exe" compile --dir res -o out\res.zip || goto :err
"%BT%\aapt2.exe" link -o out\base.apk -I "%PLAT%" --manifest AndroidManifest.xml out\res.zip || goto :err

echo [2/6] javac...
"%JAVA_HOME%\bin\javac.exe" -encoding UTF-8 -classpath "%PLAT%" -d obj src\com\biller\notify\*.java || goto :err

echo [3/6] d8 dex...
call "%BT%\d8.bat" --release --lib "%PLAT%" --output out obj\com\biller\notify\*.class || goto :err

echo [4/6] package...
cd out
if not exist classes.dex (
  echo classes.dex missing
  goto :err
)
"%JAVA_HOME%\bin\jar.exe" -ufM base.apk classes.dex || goto :err
cd ..

echo [5/6] zipalign...
"%BT%\zipalign.exe" -f 4 out\base.apk out\aligned.apk || goto :err

echo [6/6] sign...
if not exist biller.keystore (
  "%JAVA_HOME%\bin\keytool.exe" -genkeypair -keystore biller.keystore -alias biller -storepass %KEYSTORE_PASS% -keypass %KEYSTORE_PASS% -dname "CN=Biller" -keyalg RSA -keysize 2048 -validity 10000 || goto :err
)
call "%BT%\apksigner.bat" sign --ks biller.keystore --ks-pass pass:%KEYSTORE_PASS% --key-pass pass:%KEYSTORE_PASS% --out "%OUT%\Biller.apk" out\aligned.apk || goto :err

echo BUILD OK: %OUT%\Biller.apk
exit /b 0
:err
echo BUILD FAILED
exit /b 1

@echo off
title Build MusicGit Android APK
echo ===================================================
echo        MEMULAI BUILD MUSICGIT ANDROID APK
echo ===================================================
echo.

if "%JAVA_HOME%"=="" (
    for /d %%i in ("C:\Program Files\Eclipse Adoptium\jdk-17*") do set "JAVA_HOME=%%i"
)
if "%JAVA_HOME%"=="" (
    if exist "C:\Program Files\Android\Android Studio\jbr" set "JAVA_HOME=C:\Program Files\Android\Android Studio\jbr"
)
if not "%JAVA_HOME%"=="" set "PATH=%JAVA_HOME%\bin;%PATH%"

cd /d "%~dp0\android"

if exist gradlew.bat (
    echo Menjalankan Gradle Build APK...
    call gradlew.bat assembleDebug
) else (
    echo Menjalankan Gradle Assemble...
    gradle assembleDebug
)

if errorlevel 1 (
    echo.
    echo ===================================================
    echo [GAGAL] Gradle Build APK gagal! Periksa error di atas.
    echo ===================================================
    pause
    exit /b 1
)

echo.
echo ===================================================
echo File APK Anda berada di:
echo %~dp0android\app\build\outputs\apk\debug\app-debug.apk
echo ===================================================
pause

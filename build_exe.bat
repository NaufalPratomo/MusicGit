@echo off
title Build MusicGit Desktop EXE (Windows)
cd /d "%~dp0"

set "APP_VERSION="
for /f "usebackq delims=" %%v in (`powershell -NoProfile -Command "(Get-Content 'package.json' -Raw | ConvertFrom-Json).version"`) do set "APP_VERSION=%%v"
if "%APP_VERSION%"=="" set "APP_VERSION=2.3.3"

echo ========================================================
echo   Membangun File Executable (.exe) MusicGit v%APP_VERSION%
echo ========================================================
echo.

echo 1. Membersihkan folder build dan dist lama...
if exist "build" rmdir /s /q "build"
if exist "dist" rmdir /s /q "dist"
mkdir "dist"

echo.
echo 2. Memeriksa dependensi Python...
pip install -r requirements.txt
pip install pyinstaller

echo.
echo 3. Menjalankan PyInstaller untuk MusicGit...
pyinstaller --noconfirm --onedir --windowed --name "MusicGit" --icon "app_icon.ico" --add-data "frontend;frontend" --add-data "app_icon.ico;." --hidden-import "webview" --hidden-import "webview.platforms.winforms" --hidden-import "webview.platforms.edgechromium" --hidden-import "clr" --hidden-import "clr_loader" --hidden-import "pythonnet" --hidden-import "bottle" --hidden-import "proxy_tools" --hidden-import "uvicorn.logging" --hidden-import "uvicorn.loops" --hidden-import "uvicorn.loops.auto" --hidden-import "uvicorn.protocols" --hidden-import "uvicorn.protocols.http" --hidden-import "uvicorn.protocols.http.auto" --hidden-import "uvicorn.protocols.websockets" --hidden-import "uvicorn.protocols.websockets.auto" --hidden-import "mutagen" --hidden-import "mutagen.mp3" --hidden-import "mutagen.mp4" --hidden-import "mutagen.id3" --hidden-import "PIL" --hidden-import "yt_dlp" --hidden-import "tkinter" --hidden-import "tkinter.filedialog" --hidden-import "requests" run.py

echo.
echo 4. Menyalin ffmpeg.exe ke folder dist\MusicGit...
if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe" (
    copy /Y "%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe" "dist\MusicGit\ffmpeg.exe"
) else if exist "ffmpeg.exe" (
    copy /Y "ffmpeg.exe" "dist\MusicGit\ffmpeg.exe"
)

echo.
echo 5. Menyinkronkan APK Android terbaru jika tersedia...
if exist "android\app\build\outputs\apk\debug\app-debug.apk" (
    copy /Y "android\app\build\outputs\apk\debug\app-debug.apk" "dist\MusicGit-v%APP_VERSION%-Android.apk"
)

echo.
echo 6. Memeriksa Inno Setup untuk membuat file installer Setup (.exe)...
set "ISCC_EXE="
if exist "C:\Program Files (x86)\Inno Setup 6\iscc.exe" set "ISCC_EXE=C:\Program Files (x86)\Inno Setup 6\iscc.exe"
if exist "C:\Program Files\Inno Setup 6\iscc.exe" set "ISCC_EXE=C:\Program Files\Inno Setup 6\iscc.exe"
if exist "%LocalAppData%\Programs\Inno Setup 6\iscc.exe" set "ISCC_EXE=%LocalAppData%\Programs\Inno Setup 6\iscc.exe"
if exist "%USERPROFILE%\AppData\Local\Programs\Inno Setup 6\iscc.exe" set "ISCC_EXE=%USERPROFILE%\AppData\Local\Programs\Inno Setup 6\iscc.exe"

if "%ISCC_EXE%"=="" goto NO_INNO
echo    Inno Setup ditemukan: %ISCC_EXE%
echo    Mengompilasi dist\MusicGit-v%APP_VERSION%-Setup.exe...
"%ISCC_EXE%" "/DMyAppVersion=%APP_VERSION%" installer.iss
echo    File Installer: dist\MusicGit-v%APP_VERSION%-Setup.exe
goto INNO_DONE

:NO_INNO
echo    (Peringatan) Inno Setup tidak terdeteksi. Silakan pasang Inno Setup untuk mengompilasi installer Setup.exe.

:INNO_DONE

echo.
echo ========================================================
echo   BUILD DESKTOP WINDOWS SELESAI!
echo   Folder App : dist\MusicGit\MusicGit.exe
if exist "dist\MusicGit-v%APP_VERSION%-Setup.exe" echo   Installer  : dist\MusicGit-v%APP_VERSION%-Setup.exe
if exist "dist\MusicGit-v%APP_VERSION%-Android.apk" echo   Android    : dist\MusicGit-v%APP_VERSION%-Android.apk
echo ========================================================




@echo off
cd /d "%~dp0"
python -m pip install edge-tts imageio-ffmpeg pyinstaller
python -m PyInstaller --onefile --name VocabVideoMaker --add-data "index.html;." --collect-all edge_tts --collect-all imageio_ffmpeg app.py
echo Your app is in the dist folder.
pause

#!/bin/sh
# Run in the infer-1 desktop user's account.
set -eu
cd "$(dirname "$0")"
bin="$HOME/.local/bin/infer-audio-recorder"
menu="$HOME/.local/share/applications/local.pjlab.InferRecorder.desktop"
desktop=$(xdg-user-dir DESKTOP)
install -d "$(dirname "$bin")" "$(dirname "$menu")" "$desktop"
install -m 755 recorder.py "$bin"
cat > "$menu" <<EOF
[Desktop Entry]
Type=Application
Name=infer-1 录音
Comment=查看播放声与麦克风波形，录音到桌面
Exec="$bin"
Icon=audio-input-microphone
Terminal=false
Categories=AudioVideo;Audio;Recorder;
StartupNotify=true
EOF
desktop-file-validate "$menu"
install -m 755 "$menu" "$desktop/infer-1 录音.desktop"
gio set "$desktop/infer-1 录音.desktop" metadata::trusted true

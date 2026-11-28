#!/bin/bash
# Создаёт приложение «Тендеры 223-ФЗ» в папке «Программы» пользователя
# и ярлык на рабочем столе. Запуск из папки программы:
#     bash macos/install_app.sh
set -euo pipefail

APP_NAME="Тендеры 223-ФЗ"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
APP="$HOME/Applications/$APP_NAME.app"

echo "Папка программы: $REPO"

# macOS (TCC) не даёт приложениям, запущенным значком, читать «Рабочий стол»,
# «Документы» и «Загрузки», поэтому программа должна лежать вне этих папок.
case "$REPO/" in
  "$HOME/Desktop/"*|"$HOME/Documents/"*|"$HOME/Downloads/"*)
    echo
    echo "Программа лежит в защищённой папке macOS ($REPO)."
    echo "Из значка она там не запустится. Перенесите её в домашнюю папку и повторите:"
    echo "  mv \"$REPO\" ~/tender-search && rm -rf ~/tender-search/.venv && cd ~/tender-search && bash macos/install_app.sh"
    exit 1;;
esac

# 1. Python-окружение и зависимости (включая pywebview для собственного окна)
if [ ! -x "$REPO/.venv/bin/python" ]; then
  echo "Создаю окружение Python…"
  python3 -m venv "$REPO/.venv"
fi
"$REPO/.venv/bin/python" -m pip install -q --upgrade pip
"$REPO/.venv/bin/python" -m pip install -q -r "$REPO/requirements.txt" pywebview

# 2. Каркас приложения
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>$APP_NAME</string>
  <key>CFBundleDisplayName</key><string>$APP_NAME</string>
  <key>CFBundleIdentifier</key><string>local.tender-search</string>
  <key>CFBundleExecutable</key><string>tenders</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.2</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST

cat > "$APP/Contents/MacOS/tenders" <<SH
#!/bin/bash
cd "$REPO"
export TENDER_APP_ICON="\$(dirname "\$0")/../Resources/AppIcon.icns"
export TENDER_APP_NAME="$APP_NAME"
exec "$REPO/.venv/bin/python" -m tender_search app >>"\$HOME/Library/Logs/tender-search.log" 2>&1
SH
chmod +x "$APP/Contents/MacOS/tenders"

# 3. Значок
ICONSET="$(mktemp -d)/AppIcon.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$REPO/macos/icon.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) "$REPO/macos/icon.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"
touch "$APP"

# 4. Ярлык на рабочем столе
ln -sfn "$APP" "$HOME/Desktop/$APP_NAME"

echo
echo "Готово: $APP"
echo "Ярлык на рабочем столе: «${APP_NAME}». Чтобы закрепить в Dock — запустите и выберите"
echo "правой кнопкой по значку в Dock: Параметры → Оставить в Dock."
open "$APP"

#!/bin/bash
# 曲の一覧から曲を流すためのアプリを作り、~/Applications に入れる。曲を流したい Mac ごとに 1 度実行する。
set -euo pipefail

dir=$(cd "$(dirname "$0")" && pwd)
dest="$HOME/Applications/Recent Albums Player.app"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
app="$tmp/Recent Albums Player.app"
mkdir -p "$app/Contents/MacOS" "$HOME/Applications"

cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleIdentifier</key><string>dev.delphinus.recent-albums-player</string>
	<key>CFBundleName</key><string>Recent Albums Player</string>
	<key>CFBundleExecutable</key><string>RecentAlbumsPlayer</string>
	<key>CFBundlePackageType</key><string>APPL</string>
	<key>CFBundleShortVersionString</key><string>1.0</string>
	<key>LSMinimumSystemVersion</key><string>14.0</string>
	<key>LSUIElement</key><true/>
	<key>NSAppleEventsUsageDescription</key><string>選んだ曲を Music.app で流すために使います。</string>
	<key>CFBundleURLTypes</key>
	<array><dict>
		<key>CFBundleURLName</key><string>dev.delphinus.recent-albums-player</string>
		<key>CFBundleURLSchemes</key><array><string>recent-albums</string></array>
	</dict></array>
</dict>
</plist>
PLIST

swiftc -O "$dir/main.swift" -o "$app/Contents/MacOS/RecentAlbumsPlayer"
# 開発用の証明書があればそれで署名する。無ければ ad-hoc になり、作り直すたびに Music.app を操作する許可を求められる
identity=$(security find-identity -v -p codesigning | awk '/Apple Development|Developer ID Application/ {print $2; exit}')
codesign --force --sign "${identity:--}" "$app"

rm -rf "$dest"
mv "$app" "$dest"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$dest"
echo "installed: $dest"

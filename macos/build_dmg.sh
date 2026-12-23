#!/bin/bash
# Sign, pack and verify the Tongyu DMG. Runs on a macOS arm64 runner only.
set -euo pipefail

STAGE="${RUNNER_TEMP}/dmg-root"
APP="${STAGE}/Tongyu.app"
DMG="${RUNNER_TEMP}/Tongyu-0.8.23-macOS-arm64.dmg"
ENT="${GITHUB_WORKSPACE}/macos/entitlements.plist"
FS="${DMG_FS:-APFS}"

log() { printf '\n==> %s\n' "$1"; }

log "检查内嵌 Python 运行时与架构"
PY="${APP}/Contents/Resources/python_env/bin/python3.11"
file "$PY"
if [ "$(uname -m)" = "arm64" ]; then
  "$PY" -c \
    'import sys, httpx, importlib.util; assert sys.version_info[:2] == (3,11); assert importlib.util.find_spec("PySide6") is None; print("python", sys.version.split()[0], "httpx", httpx.__version__)'
else
  echo "x86_64 构建机：跳过执行 arm64 二进制（结构与签名仍由 codesign 校验）"
fi

# ---- optionally import a Developer ID certificate into a temp keychain ----
if [ -n "${MAC_CERT_P12_B64:-}" ]; then
  log "导入 Developer ID Application 证书"
  KEYCHAIN="${RUNNER_TEMP}/build.keychain-db"
  P12="${RUNNER_TEMP}/cert.p12"
  echo "$MAC_CERT_P12_B64" | base64 --decode > "$P12"
  security create-keychain -p "$RUNNER_TEMP" "$KEYCHAIN"
  security set-keychain-settings -lut 21600 "$KEYCHAIN"
  security unlock-keychain -p "$RUNNER_TEMP" "$KEYCHAIN"
  security import "$P12" -k "$KEYCHAIN" -P "${MAC_CERT_PASSWORD:-}" \
    -T /usr/bin/codesign -T /usr/bin/security
  security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$RUNNER_TEMP" "$KEYCHAIN"
  security list-keychains -d user -s "$KEYCHAIN" $(security list-keychains -d user | tr -d '"')
  SIGN_IDENTITY="${MAC_SIGN_IDENTITY:-$(security find-identity -v -p codesigning "$KEYCHAIN" | awk -F'"' '/Developer ID Application/{print $2; exit}')}"
else
  SIGN_IDENTITY=""
fi

log "签名应用及全部嵌套组件 (${SIGN_IDENTITY:-ad-hoc})"
if [ -n "$SIGN_IDENTITY" ]; then
  while IFS= read -r -d '' helper; do
    codesign --force --deep --sign "$SIGN_IDENTITY" --options runtime \
      --timestamp --entitlements "$ENT" "$helper"
  done < <(find "$APP/Contents/Frameworks" -name '*.app' -type d -print0)
  codesign --force --deep --sign "$SIGN_IDENTITY" --options runtime \
    --timestamp --entitlements "$ENT" "$APP"
else
  # Ad-hoc still produces _CodeSignature/CodeResources and a valid bundle seal.
  codesign --force --deep --sign - "$APP"
fi

log "校验签名"
codesign --verify --deep --strict --verbose=2 "$APP"
codesign -dvvv "$APP" 2>&1 | grep -E 'Identifier=|TeamIdentifier=|Signature=|flags=' || true

log "用 hdiutil 生成 ${FS} 只读压缩镜像"
rm -f "$DMG"
if ! hdiutil create -volname "Tongyu 0.8.23" -srcfolder "$STAGE" \
      -fs "$FS" -format UDZO -ov "$DMG"; then
  echo "${FS} 失败，回退 HFS+"; 
  hdiutil create -volname "Tongyu 0.8.23" -srcfolder "$STAGE" \
      -fs 'HFS+' -format UDZO -ov "$DMG"
fi
hdiutil imageinfo "$DMG" | grep -E 'Format:|Checksum Type|Class Name|Software' || true

log "挂载自检"
ATTACH_LOG="${RUNNER_TEMP}/attach.log"
if ! hdiutil attach "$DMG" -nobrowse -readonly 2>&1 | tee "$ATTACH_LOG"; then
  echo "hdiutil attach 失败"; exit 1
fi
# Volume name contains spaces; grab the full /Volumes/... path up to the tab.
MOUNT="$(grep -oE '/Volumes/[^[:cntrl:]]*' "$ATTACH_LOG" | head -1 | sed 's/[[:space:]]*$//')"
echo "  挂载点: [$MOUNT]"
[ -n "$MOUNT" ] && [ -f "$MOUNT/Tongyu.app/Contents/MacOS/Electron" ] || {
  echo "挂载自检失败"; exit 1; }
echo "  挂载成功，app 结构完整"
hdiutil detach "$MOUNT" >/dev/null || true

if [ -n "$SIGN_IDENTITY" ]; then
  log "签名 dmg"
  codesign --force --sign "$SIGN_IDENTITY" --timestamp "$DMG"
  codesign --verify --verbose=2 "$DMG"
fi

if [ -n "${MAC_NOTARY_APPLE_ID:-}" ] && [ -n "$SIGN_IDENTITY" ]; then
  log "提交 Apple 公证并装订票据"
  xcrun notarytool submit "$DMG" \
    --apple-id "$MAC_NOTARY_APPLE_ID" \
    --team-id "$MAC_NOTARY_TEAM_ID" \
    --password "$MAC_NOTARY_PASSWORD" --wait
  xcrun stapler staple "$DMG"
  xcrun stapler validate "$DMG"
  spctl -a -vvv -t install "$DMG" || true
fi

log "完成"
ls -lh "$DMG"
shasum -a 256 "$DMG"

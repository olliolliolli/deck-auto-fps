#!/bin/bash
# Збирає AutoFPS.zip, готовий до "Install Plugin from Zip" у Decky.
# Потрібен Node.js 18+ (на ПК або в Desktop Mode).
set -e
cd "$(dirname "$0")"
if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi
npx tsc --noEmit -p .
npm run build
rm -rf out && mkdir -p out/AutoFPS
cp -r dist plugin.json package.json main.py README.md LICENSE THIRD_PARTY_NOTICES.md out/AutoFPS/
rm -f out/AutoFPS/dist/*.map            # карта коду для налагодження — у пакет не кладемо
cp -r defaults/* out/AutoFPS/
# номер збірки CI (BUILD=${{ github.run_number }}) — у package.json пакета: «Перевірити оновлення» порівнює й збірку
if [ -n "${BUILD:-}" ]; then
  node -e 'const f=process.argv[1],p=JSON.parse(require("fs").readFileSync(f,"utf8"));p.build=Number(process.argv[2]);require("fs").writeFileSync(f,JSON.stringify(p,null,2)+"\n")' out/AutoFPS/package.json "$BUILD"
fi
(cd out && zip -qr ../AutoFPS.zip AutoFPS)
echo "Готово: $(pwd)/AutoFPS.zip"

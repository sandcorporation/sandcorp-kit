#!/usr/bin/env bash
# 데모 웹 시각 기준선의 글꼴 — Playwright 이미지(`mcr.microsoft.com/playwright:v1.65.0-noble`)에 든 글꼴
# 패키지와 fontconfig 설정을 판 고정으로 받아 <폴더> 에 풀고, 그 글꼴만 보이는 fontconfig 설정 파일 경로를
# 찍는다. 러너·개발 기계에 따로 깔린 글꼴은 보이지 않는다(대체 글꼴이 바뀌면 글자 폭·배치가 달라진다).
#
#   export FONTCONFIG_FILE="$(tools/pw-fonts.sh ~/.cache/kit-pw-fonts)"
#
# 이미 풀려 있으면 받지 않는다(CI 는 <폴더> 를 캐시한다). 패키지 목록·conf.d 차례는 그 이미지의
# `dpkg -l` 과 `/etc/fonts/conf.d` 그대로다 — Playwright 판을 올리면 새 이미지에서 다시 뽑는다.
set -euo pipefail

root="${1:?사용: tools/pw-fonts.sh <폴더>}"
mkdir -p "$root"
root="$(cd "$root" && pwd)"
conf="$root/fonts.conf"

# 바꾸면 이 값도 바꾼다 — 캐시 키(pr-check.yml)가 이 파일의 해시다.
mirror="${UBUNTU_MIRROR:-http://archive.ubuntu.com/ubuntu}"
debs=(
  "9df0579cd298a1f2b7a40efd519c849745aecd193a09733cf4d1032284a62bbf pool/main/f/fontconfig/fontconfig-config_2.15.0-1.1ubuntu2_amd64.deb"
  "c8283ec9ca390e6ad8d2114cb0942182db62bb97f5142c2f955218fc5f2027b4 pool/main/f/fonts-freefont/fonts-freefont-ttf_20211204+svn4273-2_all.deb"
  "71e63f0f88cca672fbb24ed27873d799d8c37233f001aa0bbcdc2f303b1b98a2 pool/universe/f/fonts-ipafont/fonts-ipafont-gothic_00303-21ubuntu1_all.deb"
  "065c2ab1abc9108b17d401016dc594b79750904390f095845c93bb06e1153acc pool/main/f/fonts-liberation/fonts-liberation_2.1.5-3_all.deb"
  "b102b62ce6a7313315223cff5e052bdf8fc0ad162c9e961ce0dc2202bc139ce2 pool/main/f/fonts-noto-color-emoji/fonts-noto-color-emoji_2.047-0ubuntu0.24.04.1_all.deb"
  "888038637a15d11993e3a9ddd50f6391a704918b2e38fe75b2f4d74b4fcfda9a pool/universe/f/fonts-tlwg/fonts-tlwg-loma-otf_0.7.3-1_all.deb"
  "56c9d46ce8223fa29c28eaeb99cabfc3a3159d3eec58f0bbbea839953f4cf363 pool/universe/u/unifont/fonts-unifont_15.1.01-1build1_all.deb"
  "496969d65dc5664a3291e678d5cbef6815dc308ee5bf37b656c00af2cb490410 pool/universe/f/fonts-wqy-zenhei/fonts-wqy-zenhei_0.9.45-8_all.deb"
  "d4a63d4da9f6d58467ccaa22b7b26c009ab46b07f0b1be2138d3bb037e74d2cb pool/universe/x/xfonts-cyrillic/xfonts-cyrillic_1.0.5+nmu1_all.deb"
  "517f73a4f6e37332addffe6ff1795d5371f2f9c0863781efc31c4613f69993de pool/main/x/xfonts-scalable/xfonts-scalable_1.0.3-1.3_all.deb"
)
# 이미지의 /etc/fonts/conf.d (이름 차례로 읽힌다). 10-hinting-slight·10-sub-pixel-rgb·11-lcdfilter-default 는
# 패키지 파일이 아니라 설치 때(debconf) 걸리는 고리라 여기 적는다.
links=(
  10-hinting-slight 10-scale-bitmap-fonts 10-sub-pixel-rgb 10-yes-antialias 11-lcdfilter-default
  20-unhint-small-vera 25-wqy-zenhei 30-metric-aliases 40-nonlatin 45-generic 45-latin 48-spacing
  49-sansserif 50-user 51-local 60-generic 60-latin 64-wqy-zenhei 65-fonts-ipafont-gothic
  65-fonts-persian 65-nonlatin 69-unifont 70-no-bitmaps-except-emoji 80-delicious 90-synthetic
)

if [ ! -f "$conf" ]; then
  fs="$root/fs"
  mkdir -p "$root/debs" "$fs" "$root/conf.d" "$root/cache"
  for line in "${debs[@]}"; do
    sum="${line%% *}" path="${line#* }"
    deb="$root/debs/${path##*/}"
    [ -f "$deb" ] || curl -fsSL --retry 3 -o "$deb" "$mirror/$path" >&2
    echo "$sum  $deb" | sha256sum -c --quiet - >&2
    dpkg-deb -x "$deb" "$fs"
  done
  # fonts-ipafont-gothic 의 설치 스크립트가 거는 대안(update-alternatives) 고리.
  ln -sfn ../opentype/ipafont-gothic/ipag.ttf "$fs/usr/share/fonts/truetype/fonts-japanese-gothic.ttf"
  for name in "${links[@]}"; do
    for dir in "$fs/usr/share/fontconfig/conf.avail" "$fs/etc/fonts/conf.avail"; do
      [ -f "$dir/$name.conf" ] && ln -sfn "$dir/$name.conf" "$root/conf.d/$name.conf" && break
    done
    [ -e "$root/conf.d/$name.conf" ] || { echo "conf.avail 에 없음: $name" >&2; exit 1; }
  done
  # 패키지의 fonts.conf 에서 글꼴 폴더·conf.d·캐시 자리만 이 폴더로 바꾼다(사용자 글꼴 폴더도 뺀다).
  awk -v fonts="$fs/usr/share/fonts" -v confd="$root/conf.d" -v cache="$root/cache" '
    /<dir[ >]/ { if (!d++) print "\t<dir>" fonts "</dir>"; next }
    /<include ignore_missing="yes">conf.d<\/include>/ { print "\t<include>" confd "</include>"; next }
    /<cachedir[ >]/ { if (!c++) print "\t<cachedir>" cache "</cachedir>"; next }
    { print }
  ' "$fs/etc/fonts/fonts.conf" > "$conf.tmp"
  FONTCONFIG_FILE="$conf.tmp" fc-cache -f >&2 2>/dev/null || true
  mv "$conf.tmp" "$conf"
  rm -f "$root"/debs/*.deb
fi
echo "$conf"

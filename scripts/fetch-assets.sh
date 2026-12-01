#!/bin/bash
# 下载运行所需的三方静态资源（不纳入版本库，避免仓库臃肿）
#   china.json       全国省级边界（阿里 DataV GeoAtlas）
#   geo/<adcode>.json 各省级地市边界，用于地图下钻
#   echarts.min.js   ECharts 图表库
#
# 用法：bash scripts/fetch-assets.sh
set -euo pipefail
cd "$(dirname "$0")/.."

DATAV="https://geo.datav.aliyun.com/areas_v3/bound"
ECHARTS_VER="5.5.1"
ECHARTS_URL="https://cdn.jsdelivr.net/npm/echarts@${ECHARTS_VER}/dist/echarts.min.js"

# 与 rebuild_map.py 的 PROV_ADCODE 保持一致（27 个可下钻省份）
ADCODES="130000 140000 150000 210000 220000 230000 320000 330000 340000 350000 360000 370000
410000 420000 430000 440000 450000 460000 510000 520000 530000 540000 610000 620000 630000
640000 650000"

mkdir -p geo

echo "==> china.json"
curl -fsSL --retry 3 -o china.json.tmp "$DATAV/100000_full.json" && mv china.json.tmp china.json
echo "    $(du -h china.json | cut -f1)"

echo "==> geo/*.json（$(echo $ADCODES | wc -w | tr -d ' ') 个省）"
for code in $ADCODES; do
  if [ -s "geo/$code.json" ]; then echo "    skip $code"; continue; fi
  curl -fsSL --retry 3 -o "geo/$code.json.tmp" "$DATAV/${code}_full.json" \
    && mv "geo/$code.json.tmp" "geo/$code.json" && echo "    ok $code" \
    || echo "    FAIL $code（可稍后重跑本脚本）"
done

echo "==> echarts.min.js (v$ECHARTS_VER)"
curl -fsSL --retry 3 -o echarts.min.js.tmp "$ECHARTS_URL" && mv echarts.min.js.tmp echarts.min.js
echo "    $(du -h echarts.min.js | cut -f1)"

echo
echo "完成。缺失文件可重复执行本脚本补齐（已存在的会跳过）。"
echo "注意：地图数据版权归原提供方，公开展示请遵守其许可与测绘相关规定。"

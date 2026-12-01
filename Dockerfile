FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=Asia/Shanghai

WORKDIR /app

# 数据 + 脚本（首次启动会自动拉取最新数据并重建页面）
COPY daily_fetch.py rebuild_map.py db_init.py server.py city_list.json nat_map_template.html mobile_map_template.html china.json pollen.db ./
COPY echarts.min.js ./echarts.min.js
COPY geo/ ./geo/

EXPOSE 9030

CMD ["python", "server.py"]

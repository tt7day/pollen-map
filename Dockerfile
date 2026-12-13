FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=Asia/Shanghai

# MySQL 驱动（数据层 db.py 依赖）
RUN pip install --no-cache-dir pymysql==1.1.1

WORKDIR /app

# 代码与模板（运行时通过 -v 挂载宿主机目录覆盖，镜像仅作兜底）
# 注意：index.html / national_2year.json 是运行产物，不 COPY 进镜像；
#      数据库在阿里云 RDS，容器内不再有 pollen.db
COPY *.py city_list.json nat_map_template.html mobile_map_template.html \
     china.json echarts.min.js ./
COPY geo/ ./geo/

EXPOSE 9030

CMD ["python", "server.py"]

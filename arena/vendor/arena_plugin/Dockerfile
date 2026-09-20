FROM modelbest-registry-vpc.cn-beijing.cr.aliyuncs.com/infra/python:3.11-slim

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    -i https://pypi.tuna.tsinghua.edu.cn/simple

COPY . ./
RUN pip install --no-cache-dir -e . \
    -i https://pypi.tuna.tsinghua.edu.cn/simple

EXPOSE 8000

VOLUME ["/app/data"]

CMD ["uvicorn", "arena_plugin.api:app", "--host", "0.0.0.0", "--port", "8000"]

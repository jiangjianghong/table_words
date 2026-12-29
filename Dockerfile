# 基础镜像默认使用国内 DaoCloud 镜像源，可通过 --build-arg PYTHON_IMAGE=... 切换
# 备用国内源示例：
#   docker.1ms.run/library/python:3.12-slim
#   swr.cn-north-4.myhuaweicloud.com/ddn-k8s/docker.io/library/python:3.12-slim
ARG PYTHON_IMAGE=docker.m.daocloud.io/library/python:3.12-slim
FROM ${PYTHON_IMAGE}

ARG APT_MIRROR=mirrors.tuna.tsinghua.edu.cn
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai \
    TABLE_WORDS_CONFIG=/app/config.yaml

# 替换 Debian APT 源为国内镜像（兼容 Debian 12+ debian.sources 与传统 sources.list）
RUN set -eux; \
    if [ -f /etc/apt/sources.list.d/debian.sources ]; then \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g; s|security.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    fi; \
    if [ -f /etc/apt/sources.list ]; then \
        sed -i "s|deb.debian.org|${APT_MIRROR}|g; s|security.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list; \
    fi; \
    apt-get update; \
    apt-get install -y --no-install-recommends curl ca-certificates tzdata; \
    ln -snf /usr/share/zoneinfo/${TZ} /etc/localtime; \
    echo ${TZ} > /etc/timezone; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 从国内 PyPI 源安装 uv 与锁定依赖（先导出再安装，避免 uv sync 直接回源 files.pythonhosted.org）
COPY pyproject.toml uv.lock ./
RUN set -eux; \
    pip install --no-cache-dir -i "${PIP_INDEX_URL}" uv; \
    uv export --frozen --no-dev --no-hashes --no-emit-project -o /tmp/requirements.txt; \
    uv pip install --system --no-cache --index-url "${PIP_INDEX_URL}" -r /tmp/requirements.txt; \
    rm -f /tmp/requirements.txt

# 拷贝应用代码（生产配置 config.yaml 通过挂载注入，不打入镜像）
COPY app.py config.example.yaml ./
COPY src ./src

EXPOSE 5029

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:5029/health || exit 1

CMD ["python", "app.py"]

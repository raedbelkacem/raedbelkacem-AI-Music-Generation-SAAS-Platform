# RAG context Lambda (music-architect-rag-context)
# Build from the lambda/ folder:
#   docker build -f rag.Dockerfile -t music-architect-rag .
FROM public.ecr.aws/lambda/python:3.11

# ChromaDB needs sqlite >= 3.35; Amazon Linux 2 ships an older one.
RUN yum install -y wget tar gzip gcc make && \
    wget https://www.sqlite.org/2023/sqlite-autoconf-3420000.tar.gz && \
    tar xzf sqlite-autoconf-3420000.tar.gz && \
    cd sqlite-autoconf-3420000 && \
    ./configure --prefix=/usr/local && \
    make && make install && \
    cd .. && rm -rf sqlite-autoconf-3420000* && \
    yum clean all

ENV LD_PRELOAD=/usr/local/lib/libsqlite3.so.0

# CPU-only torch keeps the image far smaller than the default CUDA build.
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu

COPY requirements-rag.txt ./
RUN pip install --no-cache-dir --only-binary=:all: -r requirements-rag.txt

COPY lambda_rag_context.py ${LAMBDA_TASK_ROOT}/

CMD ["lambda_rag_context.lambda_handler"]

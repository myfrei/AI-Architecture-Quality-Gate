FROM archguard-ingest:local
USER 0:0
COPY requirements.txt /build/api-requirements.txt
RUN python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: -r /build/api-requirements.txt \
    && install -d -o 65532 -g 65532 -m 700 /ipc/decoder
USER 65532:65532
ENTRYPOINT ["python", "-m", "archguard.api"]

FROM archguard-ingest:local AS requests
COPY --from=fixtures quiz.json cases.json request.py /app/
# The evaluation labels and generator stay in this build stage.
RUN python -c "import json, request; print(json.dumps(request.catalog()))" > /tmp/requests.json

FROM archguard-ingest:local
USER 0:0
COPY requirements.txt /build/api-requirements.txt
RUN python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: -r /build/api-requirements.txt \
    && install -d -o 65532 -g 65532 -m 700 /ipc/decoder
USER 65532:65532
COPY --from=requests /tmp/requests.json /app/requests.json
ENTRYPOINT ["python", "-m", "archguard.api"]

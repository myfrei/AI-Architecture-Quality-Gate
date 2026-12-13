FROM archguard-api:local
USER 0:0
COPY requirements.txt /build/agent-requirements.txt
RUN python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: -r /build/agent-requirements.txt \
    && python -m pip check
ENV LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
USER 65532:65532
ENTRYPOINT ["python", "-m", "archguard.api.worker"]

# Image of the back end. Everything that varies or is secret comes from environment variables at run
# time: nothing of it belongs in the image.
#
# The base image is pinned by digest: changing it needs a new approval, and it must not be replaced
# with --build-arg. Update it for each new patch of Python or of Debian.
ARG PYTHON_IMAGE=python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0

FROM ${PYTHON_IMAGE} AS dependencies
RUN python -m venv /opt/venv
COPY requirements.txt /tmp/requirements.txt
# Only wheels, so that nothing is built from source, and only the pinned packages: `pip check`
# fails the build if the list is incomplete.
RUN /opt/venv/bin/pip install --no-cache-dir --disable-pip-version-check \
        --only-binary :all: --no-deps -r /tmp/requirements.txt \
    && /opt/venv/bin/pip check \
    && /opt/venv/bin/pip uninstall --yes pip

FROM ${PYTHON_IMAGE}
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHON_DOTENV_DISABLED=1
WORKDIR /app
COPY --from=dependencies /opt/venv /opt/venv
# Owned by root, so that the process cannot change its own code.
COPY manage.py ./
COPY api ./api
COPY config ./config
COPY tirocinio_smart ./tirocinio_smart
COPY scripts ./scripts
# Compiled now: the file system can be read-only when the container runs. The permissions do not
# depend on those of the machine that builds.
RUN python -m compileall -q /app \
    && chmod -R u=rwX,go=rX /app
# Nothing is installed in a running container. The interpreter of the image, not that of the
# environment, which has no pip any more.
RUN /usr/local/bin/python -m pip uninstall --yes pip
# A number, so that Kubernetes can verify runAsNonRoot.
USER 10001:10001
EXPOSE 8080
# Exec form: the script receives SIGTERM and passes it to uvicorn, which finishes the requests under
# way within the limit set there, shorter than terminationGracePeriodSeconds. Run by `sh`, so that it
# does not depend on the execute bit of the machine that builds.
CMD ["sh", "scripts/start.sh"]

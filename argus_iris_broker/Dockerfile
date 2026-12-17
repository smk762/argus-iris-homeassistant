# The broker release this add-on runs. The image is multi-arch, so amd64 and aarch64 build from the same tag.
# (The Supervisor has deprecated build.yaml; the base image is set here only.)
ARG BUILD_FROM=ghcr.io/smk762/argus-iris:0.5.0
FROM ${BUILD_FROM}

# The image runs as uid 8120, and the Supervisor's /data is root-owned. run.py starts as root only to hand /data to
# that user, then drops to it before it starts the broker or listens on anything.
USER root
COPY rootfs/ /
CMD ["python", "/opt/iris-addon/run.py"]

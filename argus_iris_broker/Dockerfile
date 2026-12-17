# The first broker release with the read surface (argus-iris#155) and ingress (argus-iris#156).
ARG BUILD_FROM=ghcr.io/smk762/argus-iris:0.5.0
FROM ${BUILD_FROM}

# The image runs as uid 8120, and the Supervisor's /data is root-owned. run.py starts as root only to hand /data to
# that user, then drops to it before it starts the broker or listens on anything.
USER root
COPY rootfs/ /
CMD ["python", "/opt/iris-addon/run.py"]

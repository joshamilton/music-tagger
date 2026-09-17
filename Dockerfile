FROM mambaorg/micromamba:2.9.0

COPY --chown=$MAMBA_USER:$MAMBA_USER config/music-tagger.yml /tmp/music-tagger.yml

# Installed into the base env so no `micromamba run -n ...` prefix is needed
RUN micromamba install -y -n base -f /tmp/music-tagger.yml && \
    micromamba clean --all --yes

ARG MAMBA_DOCKERFILE_ACTIVATE=1

# `docker exec` / VS Code's "Attach to Running Container" bypass the image's ENTRYPOINT (which is what normally activates the micromamba env), so PATH is set directly here to make python/sox/pytest available in any shell.
ENV PATH="/opt/conda/bin:$PATH"

# /etc/profile resets PATH before sourcing /etc/profile.d/*.sh, which would otherwise wipe out the ENV PATH above for login shells (e.g. VS Code's integrated terminal). Re-add it there so it survives that reset too.
USER root
RUN echo 'export PATH="/opt/conda/bin:$PATH"' > /etc/profile.d/musictagger-path.sh && \
    chmod +r /etc/profile.d/musictagger-path.sh
USER $MAMBA_USER

WORKDIR /workspace
COPY --chown=$MAMBA_USER:$MAMBA_USER . .

CMD ["sleep", "infinity"]

# Sandbox image for the "rust-cli" stack: Rust with rustfmt and clippy, and the crates a
# command-line tool may use (clap, serde, serde_json, anyhow) already downloaded, because
# builds run without network. Cargo runs offline and resolves them from this registry.
FROM rust:1.100-slim-bookworm@sha256:e7e97f5b70b6b2ddad4aa07a235d2cf56863618ea254483aebf9e93fbac6f3bc
RUN rustup component add clippy rustfmt
RUN mkdir -p /tmp/warm && cd /tmp/warm \
 && cargo init --bin --name warm . \
 && cargo add clap@4.6.10 --features derive \
 && cargo add serde@1.0.229 --features derive \
 && cargo add serde_json@1.0.154 anyhow@1.0.105 \
 && cargo fetch \
 && cd / && rm -rf /tmp/warm \
 && chmod -R a+rX "$CARGO_HOME"
ENV CARGO_NET_OFFLINE=true \
    CARGO_TERM_COLOR=never
WORKDIR /work

# Written by Ymer Factory. Build with: docker build -t app .  Run: docker run --rm app --help
FROM rust:1.100-slim-bookworm AS build
WORKDIR /src
COPY . .
RUN cargo build --release && mkdir /out \
 && find target/release -maxdepth 1 -type f -perm -u+x -exec cp {} /out/app \;

FROM debian:bookworm-slim
COPY --from=build /out/app /usr/local/bin/app
USER nobody
ENTRYPOINT ["/usr/local/bin/app"]

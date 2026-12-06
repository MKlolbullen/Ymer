Needs Rust 1.100 or newer (install with rustup).

```sh
cargo test                     # the tests
cargo run -- --help            # run it
cargo build --release          # the program, in target/release/
cargo install --path .         # install it on this computer
```

The CI workflow builds release binaries for Linux, Windows and macOS and keeps them as
workflow artifacts.

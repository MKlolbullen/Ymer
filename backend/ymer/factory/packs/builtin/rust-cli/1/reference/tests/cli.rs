use std::io::Write;
use std::process::{Command, Stdio};

fn program() -> Command {
    Command::new(env!("CARGO_BIN_EXE_{{slug}}"))
}

#[test]
fn counts_standard_input_as_json() {
    let mut child = program()
        .args(["count", "--json"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("the program starts");
    child
        .stdin
        .take()
        .expect("stdin")
        .write_all(b"a b\nc\n")
        .expect("write");
    let out = child.wait_with_output().expect("the program ends");
    assert!(out.status.success());
    let json: serde_json::Value = serde_json::from_slice(&out.stdout).expect("JSON");
    assert_eq!(json["words"], 3);
}

#[test]
fn a_missing_file_is_an_error() {
    let out = program()
        .args(["count", "no-such-file.txt"])
        .output()
        .expect("runs");
    assert!(!out.status.success());
    assert!(String::from_utf8_lossy(&out.stderr).contains("could not read"));
}

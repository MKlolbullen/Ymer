//! {{title}}.
//! {{detail}}
//! Placeholder written by the demo agent.
#![allow(non_snake_case)]

fn {{name}}() -> (&'static str, bool) {
    ("{{title}}", true)
}

#[test]
fn {{name}}_is_ready() {
    assert!({{name}}().1);
}

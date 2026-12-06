use serde::Serialize;

/// What `count` reports about a text.
#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct Counts {
    pub lines: usize,
    pub words: usize,
    pub chars: usize,
}

/// Counts the lines, words and characters (not bytes) of `text`.
pub fn count(text: &str) -> Counts {
    Counts {
        lines: text.lines().count(),
        words: text.split_whitespace().count(),
        chars: text.chars().count(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counts_lines_words_and_characters() {
        assert_eq!(
            count("one two\nthree é\n"),
            Counts {
                lines: 2,
                words: 4,
                chars: 16
            }
        );
    }

    #[test]
    fn empty_text_has_nothing() {
        assert_eq!(
            count(""),
            Counts {
                lines: 0,
                words: 0,
                chars: 0
            }
        );
    }
}

# top_words

`sh top_words.sh FILE` prints the 3 most frequent words of FILE.

- Lower-case the text first. A word is then a run of the letters `a` to `z`. Every other
  character (digits, punctuation, spaces, line ends) separates words, so `Don't` is the two
  words `don` and `t`.
- Print one line per word: the count, one space, the word. Nothing else.
- The most frequent word comes first. Words with the same count are in alphabetical order.

`sample.expected` holds the right output for `sample.txt`.

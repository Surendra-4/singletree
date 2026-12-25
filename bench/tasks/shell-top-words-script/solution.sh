#!/bin/sh
set -eu
cat > top_words.sh <<'EOF'
#!/bin/sh
# Print the 3 most frequent words of the file given as the first argument.
tr 'A-Z' 'a-z' < "$1" | tr -cs 'a-z' '\n' | grep . | sort | uniq -c |
    sed 's/^ *//' | sort -k1,1nr -k2,2 | head -n 3
EOF

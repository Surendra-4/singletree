import { useEffect, useRef, useState } from "react";

/**
 * A session's title, edited in place. Enter or leaving the field gives the new title, Escape
 * or a title that is empty or unchanged gives null. It answers once.
 */
export function TitleInput({
  title,
  onDone,
}: {
  title: string;
  onDone: (next: string | null) => void;
}) {
  const [draft, setDraft] = useState(title);
  const input = useRef<HTMLInputElement>(null);
  const answered = useRef(false);

  useEffect(() => input.current?.select(), []);

  const answer = (keep: boolean) => {
    if (answered.current) return;
    answered.current = true;
    const next = draft.trim();
    onDone(keep && next !== "" && next !== title ? next : null);
  };

  return (
    <input
      ref={input}
      className="title-input"
      aria-label="Session title"
      value={draft}
      maxLength={200}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => answer(true)}
      onKeyDown={(event) => {
        if (event.key === "Enter" && !event.nativeEvent.isComposing) {
          // The key ends here: focus moves on with the answer, and must not press what it lands on.
          event.preventDefault();
          answer(true);
        } else if (event.key === "Escape") {
          event.stopPropagation();
          answer(false);
        }
      }}
    />
  );
}

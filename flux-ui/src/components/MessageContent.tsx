import React from "react";

interface MessageContentProps {
  text: string;
}

function renderInline(line: string, keyPrefix: string): React.ReactNode[] {
  const tokens: React.ReactNode[] = [];
  // Match `inline code` or **bold**
  const pattern = /(`[^`\n]+`|\*\*[^*\n]+\*\*)/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let idx = 0;

  while ((match = pattern.exec(line)) !== null) {
    if (match.index > lastIndex) {
      tokens.push(line.slice(lastIndex, match.index));
    }
    const raw = match[0];
    if (raw.startsWith("`") && raw.endsWith("`")) {
      tokens.push(
        <code key={`${keyPrefix}-c-${idx++}`} className="md-inline-code">
          {raw.slice(1, -1)}
        </code>
      );
    } else if (raw.startsWith("**") && raw.endsWith("**")) {
      tokens.push(
        <strong key={`${keyPrefix}-b-${idx++}`} className="md-bold">
          {raw.slice(2, -2)}
        </strong>
      );
    }
    lastIndex = pattern.lastIndex;
  }

  if (lastIndex < line.length) {
    tokens.push(line.slice(lastIndex));
  }
  return tokens;
}

export function MessageContent({ text }: MessageContentProps) {
  // Split into fenced code blocks and prose blocks
  const segments = text.split(/(```[\s\S]*?```)/g);

  return (
    <div className="bubble-text">
      {segments.map((segment, segIdx) => {
        if (!segment) return null;

        if (segment.startsWith("```") && segment.endsWith("```") && segment.length >= 6) {
          const inner = segment.slice(3, -3);
          const firstNewline = inner.indexOf("\n");
          const hasLang = firstNewline > 0 && /^[a-zA-Z0-9_+-]{1,20}$/.test(inner.slice(0, firstNewline).trim());
          const lang = hasLang ? inner.slice(0, firstNewline).trim() : "";
          const code = hasLang ? inner.slice(firstNewline + 1).replace(/\n$/, "") : inner.replace(/^\n|\n$/g, "");

          return (
            <pre key={`seg-${segIdx}`} className="md-code-block" tabIndex={0}>
              {lang && <span className="md-code-lang">{lang}</span>}
              <code>{code}</code>
            </pre>
          );
        }

        const lines = segment.split("\n");
        const nodes: React.ReactNode[] = [];
        let listItems: React.ReactNode[] = [];

        const flushList = (keySuffix: number) => {
          if (listItems.length > 0) {
            nodes.push(
              <ul key={`ul-${segIdx}-${keySuffix}`} className="md-list">
                {listItems}
              </ul>
            );
            listItems = [];
          }
        };

        lines.forEach((line, lineIdx) => {
          const bulletMatch = line.match(/^\s*[-*•]\s+(.*)$/);
          if (bulletMatch) {
            listItems.push(
              <li key={`li-${segIdx}-${lineIdx}`}>
                {renderInline(bulletMatch[1], `${segIdx}-${lineIdx}`)}
              </li>
            );
          } else {
            flushList(lineIdx);
            if (line.trim() === "") {
              if (lineIdx > 0 && lineIdx < lines.length - 1) {
                nodes.push(<span key={`sp-${segIdx}-${lineIdx}`} className="md-gap" aria-hidden="true" />);
              }
            } else {
              nodes.push(
                <p key={`p-${segIdx}-${lineIdx}`} className="md-para">
                  {renderInline(line, `${segIdx}-${lineIdx}`)}
                </p>
              );
            }
          }
        });

        flushList(lines.length);
        return <React.Fragment key={`seg-${segIdx}`}>{nodes}</React.Fragment>;
      })}
    </div>
  );
}

/**
 * Adapted from Kaneo's MIT-licensed mention parser. The Lia integration keeps
 * only markup extraction; project membership and recipient eligibility remain
 * authoritative service-layer checks.
 */
const MENTION_TAG_START = /<kaneo-mention(?=[\s/>])/gi;
const UUID =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const isAttributeSpace = (value: string): boolean => /\s/.test(value);

const readMentionIdAttribute = (tag: string, attributesStart: number): string | null => {
  let cursor = attributesStart;
  let id: string | null = null;

  while (cursor < tag.length - 1) {
    while (cursor < tag.length - 1 && isAttributeSpace(tag[cursor] ?? "")) cursor += 1;
    if (tag[cursor] === "/") {
      cursor += 1;
      continue;
    }

    const nameStart = cursor;
    while (
      cursor < tag.length - 1 &&
      !isAttributeSpace(tag[cursor] ?? "") &&
      !["=", "/", ">"].includes(tag[cursor] ?? "")
    ) {
      cursor += 1;
    }
    if (cursor === nameStart) return null;
    const name = tag.slice(nameStart, cursor).toLowerCase();

    while (cursor < tag.length - 1 && isAttributeSpace(tag[cursor] ?? "")) cursor += 1;
    if (tag[cursor] !== "=") continue;
    cursor += 1;
    while (cursor < tag.length - 1 && isAttributeSpace(tag[cursor] ?? "")) cursor += 1;

    const quote = tag[cursor];
    if (quote !== '"' && quote !== "'") return null;
    cursor += 1;
    const valueStart = cursor;
    while (cursor < tag.length - 1 && tag[cursor] !== quote) cursor += 1;
    if (tag[cursor] !== quote) return null;
    const value = tag.slice(valueStart, cursor);
    cursor += 1;

    if (name !== "id") continue;
    if (id !== null) return null;
    id = value;
  }

  return id;
};

const mentionOpeningTags = function* (content: string): Generator<[string, number]> {
  MENTION_TAG_START.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = MENTION_TAG_START.exec(content)) !== null) {
    const attributesStart = match.index + match[0].length;
    let cursor = attributesStart;
    let quote: '"' | "'" | null = null;

    for (; cursor < content.length; cursor += 1) {
      const character = content[cursor];
      if (quote !== null) {
        if (character === quote) quote = null;
        continue;
      }
      if (character === '"' || character === "'") {
        quote = character;
        continue;
      }
      if (character === ">") break;
      if (character === "<") break;
    }

    if (content[cursor] === ">" && quote === null) {
      yield [content.slice(match.index, cursor + 1), match[0].length];
      MENTION_TAG_START.lastIndex = cursor + 1;
    }
  }
};

export const parseMentionIds = (content: string | null | undefined): string[] => {
  if (!content) return [];

  const ids = new Set<string>();
  for (const [tag, attributesStart] of mentionOpeningTags(content)) {
    const id = (readMentionIdAttribute(tag, attributesStart) ?? "").trim();
    if (UUID.test(id)) ids.add(id.toLowerCase());
  }
  return [...ids];
};

export const newlyIntroducedMentionIds = (
  previousContent: string | null | undefined,
  nextContent: string | null | undefined,
): string[] => {
  const previousIds = new Set(parseMentionIds(previousContent));
  return parseMentionIds(nextContent).filter((id) => !previousIds.has(id));
};

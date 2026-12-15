const HTML_ENTITY_REPLACEMENTS: Readonly<Record<string, string>> = {
  amp: "&",
  apos: "'",
  bsol: "\\",
  colon: ":",
  gt: ">",
  lt: "<",
  quot: '"',
  sol: "/",
  tab: "\t",
  newline: "\n",
};

const decodeHtmlEntities = (value: string): string =>
  value.replace(
    /&(?:#(\d+);?|#x([0-9a-f]+);?|([a-z]+);)/gi,
    (match, decimal: string | undefined, hex: string | undefined, named: string | undefined) => {
      if (decimal) {
        const point = Number(decimal);
        return Number.isSafeInteger(point) && point >= 0 && point <= 0x10ffff
          ? String.fromCodePoint(point)
          : match;
      }
      if (hex) {
        const point = Number.parseInt(hex, 16);
        return Number.isSafeInteger(point) && point >= 0 && point <= 0x10ffff
          ? String.fromCodePoint(point)
          : match;
      }
      return HTML_ENTITY_REPLACEMENTS[named?.toLowerCase() ?? ""] ?? match;
    },
  );

const decodePercentSafely = (value: string): string => {
  let decoded = value;
  for (let pass = 0; pass < 3; pass += 1) {
    const next = decoded.replace(/(?:%[0-9a-f]{2})+/gi, (encoded) => {
      try {
        return decodeURIComponent(encoded);
      } catch {
        return encoded;
      }
    });
    if (next === decoded) return decoded;
    decoded = next;
  }
  return decoded;
};

const stripMalformedPercentEscapes = (value: string): string =>
  value.replace(/%(?![0-9a-f]{2})[0-9a-z]{0,2}/gi, "");

const normalizedCandidates = (value: string): string[] => {
  const htmlDecoded = decodeHtmlEntities(value);
  const percentDecoded = decodePercentSafely(htmlDecoded);
  return [
    ...new Set(
      [value, htmlDecoded, percentDecoded].map((candidate) =>
        stripMalformedPercentEscapes(candidate).replace(/[\t\n\r]/g, ""),
      ),
    ),
  ];
};

const segment = (value: string): string =>
  decodePercentSafely(value).trim().toLowerCase();

const failClosedSegment = (value: string): string =>
  stripMalformedPercentEscapes(segment(value));

export const activityRenderableValues = (activity: {
  content: unknown;
  eventData: unknown;
  externalUrl: unknown;
  externalUserAvatar: unknown;
}): unknown[] => [
  activity.content,
  activity.eventData,
  activity.externalUrl,
  activity.externalUserAvatar,
];

/**
 * Detects source-project Lia Asset routes in plain URLs, product-relative URLs,
 * URI-bearing markup, HTML entities, and percent-encoded content. The scan is
 * intentionally structural rather than host-specific because both the Pages
 * prefix and direct API URLs render in persisted rich text.
 */
export const stringContainsLiaProjectAssetReference = (
  value: string,
  organizationPublicId: string,
  projectPublicId: string,
): boolean => {
  const expectedOrganization = segment(organizationPublicId);
  const expectedProject = segment(projectPublicId);
  for (const candidate of normalizedCandidates(value)) {
    const normalized = candidate.replace(/\\/g, "/");
    const pattern = /\/api\/o\/([^/?#\s"'<>]+)\/projects\/([^/?#\s"'<>]+)\/([^?#\s"'<>]*)/gi;
    let match: RegExpExecArray | null;
    while ((match = pattern.exec(normalized))) {
      const organization = failClosedSegment(match[1] ?? "");
      const project = failClosedSegment(match[2] ?? "");
      const suffix = failClosedSegment(match[3] ?? "");
      if (
        organization === expectedOrganization &&
        project === expectedProject &&
        /(?:^|\/)assets(?:\/|$)/i.test(suffix)
      ) {
        return true;
      }
    }
  }
  return false;
};

export const valueContainsLiaProjectAssetReference = (
  value: unknown,
  organizationPublicId: string,
  projectPublicId: string,
): boolean => {
  const visited = new Set<object>();
  const visit = (candidate: unknown): boolean => {
    if (typeof candidate === "string") {
      return stringContainsLiaProjectAssetReference(
        candidate,
        organizationPublicId,
        projectPublicId,
      );
    }
    if (!candidate || typeof candidate !== "object") return false;
    if (visited.has(candidate)) return false;
    visited.add(candidate);
    if (Array.isArray(candidate)) return candidate.some(visit);
    return Object.values(candidate as Record<string, unknown>).some(visit);
  };
  return visit(value);
};

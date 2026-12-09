export function formatCompetitionDisplayName(
  country: string | null | undefined,
  name: string,
): string {
  const cleanName = name.trim();
  const cleanCountry = (country ?? "").trim();
  if (!cleanCountry || cleanCountry.toUpperCase() === "UNKNOWN") {
    return cleanName ? `Country unavailable — ${cleanName}` : "Country unavailable";
  }
  const upperName = cleanName.toUpperCase();
  const upperCountry = cleanCountry.toUpperCase();
  if (
    upperName.startsWith(`${upperCountry}: `) ||
    upperName.startsWith(`${upperCountry} | `) ||
    upperName.startsWith(`${upperCountry} — `)
  ) {
    return `${cleanCountry} — ${cleanName.slice(cleanCountry.length + 2).trim()}`;
  }
  return `${cleanCountry} — ${cleanName}`;
}

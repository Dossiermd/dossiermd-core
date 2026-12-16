// Settings offers the browser's IANA names; the server trims but preserves valid aliases.
export function kathmanduTimezone(timezones: string[]): string {
  const timezone = timezones.find(zone => /^Asia\/Kath?mandu$/.test(zone));
  if (!timezone) throw new Error("The browser must offer a Kathmandu timezone for this journey");
  return timezone;
}

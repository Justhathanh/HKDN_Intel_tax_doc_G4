// Match Vietnamese names with or without accents; never mutate the loaded records.
export function normalizeSearch(value) {
  return String(value ?? "").normalize("NFD").replace(/\p{M}/gu, "")
    .replace(/[đĐ]/g, "d").toLowerCase().trim();
}

export function matchesSearch(query, ...values) {
  const terms = normalizeSearch(query).split(/\s+/).filter(Boolean);
  const haystack = normalizeSearch(values.map(value => String(value ?? "")).join(" "));
  return terms.every(term => haystack.includes(term));
}

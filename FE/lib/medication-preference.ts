function selectionKey(userId: string, groupId: string) {
  return `healthguard:medications:elder:${userId}:${groupId}`;
}

export function rememberMedicationElder(userId: string, groupId: string, elderId: string) {
  try {
    const key = selectionKey(userId, groupId);
    if (elderId) window.localStorage.setItem(key, elderId);
    else window.localStorage.removeItem(key);
  } catch { /* The page remains usable when browser storage is unavailable. */ }
}

export function restoreMedicationElder(userId: string, groupId: string, elders: { id: string }[]) {
  let saved: string | null = null;
  try { saved = window.localStorage.getItem(selectionKey(userId, groupId)); }
  catch { /* Fall back to an accessible profile. */ }
  return elders.find((elder) => elder.id === saved)?.id ?? elders[0]?.id ?? "";
}

import type { MedicationSchedule } from "@/lib/types";

export const MAX_SCHEDULE_SELECTION = 100;

export function stoppedSchedulesFor(elderId: string, schedules: MedicationSchedule[]) {
  return schedules.filter((schedule) => schedule.elder_id === elderId && !schedule.is_active);
}

export function removableSelection(elderId: string, schedules: MedicationSchedule[], selection: { elderId: string; ids: string[] }): string[] {
  if (selection.elderId !== elderId) return [];
  const stopped = new Set(stoppedSchedulesFor(elderId, schedules).map((schedule) => schedule.id));
  return [...new Set(selection.ids)].filter((id) => stopped.has(id)).slice(0, MAX_SCHEDULE_SELECTION);
}

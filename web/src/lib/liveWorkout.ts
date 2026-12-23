// How many live workouts this tab holds open, minimized ones included. Kept apart from
// `components/LiveWorkoutShell` so the sign-in provider can ask without loading the workout editor.
let open = 0;

export function countLiveWorkout(opened: boolean): void {
  open = Math.max(0, open + (opened ? 1 : -1));
}

export const liveWorkoutRunning = (): boolean => open > 0;

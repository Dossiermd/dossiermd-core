/**
 * Patient-facing labels for audit actions.
 *
 * The dashboard's "Recent activity" feed surfaces changes to a non-technical
 * patient, so raw enum names like `record_create` or `supplement_log` would
 * confuse (and "Key unwrap · 1 key unwrap" reads as a security incident). The
 * dedicated Activity log page keeps the raw names — this humanizer is only
 * used where the dashboard opts in via `<AuditEventRow humanize />`.
 *
 * The map covers the common WRITE actions a patient recognizes; anything not
 * in the map falls back to a snake_case → sentence-case conversion.
 */

const HUMAN_LABELS: Record<string, string> = {
  // Records
  record_create: "Added a record",
  record_update: "Updated a record",
  record_delete: "Deleted a record",
  // Documents
  document_create: "Uploaded a document",
  document_update: "Updated a document",
  document_delete: "Deleted a document",
  document_parse: "Parsed a document",
  // Measurements
  measurement_create: "Logged a reading",
  measurement_update: "Updated a reading",
  measurement_delete: "Deleted a reading",
  metric_range_set: "Updated a reference range",
  metric_range_delete: "Removed a reference range",
  // Events / reminders
  event_create: "Added an event",
  event_update: "Updated an event",
  event_delete: "Deleted an event",
  reminder_create: "Set a reminder",
  // Supplements / medications
  supplement_create: "Added a supplement",
  supplement_update: "Updated a supplement",
  supplement_delete: "Removed a supplement",
  supplement_log: "Logged a dose",
  // Doses (ad-hoc)
  dose_create: "Logged a dose",
  dose_delete: "Deleted a dose",
  // Lab results
  lab_panel_create: "Added a lab panel",
  lab_panel_delete: "Deleted a lab panel",
  // Sleep
  sleep_create: "Logged sleep",
  sleep_delete: "Deleted a sleep entry",
  // Nutrition
  food_create: "Logged food",
  food_delete: "Deleted a food entry",
  nutrition_goal_update: "Updated nutrition goal",
  // Workouts
  workout_create: "Logged a workout",
  workout_update: "Updated a workout",
  workout_delete: "Deleted a workout",
  workout_goal_update: "Updated workout goal",
  // Assessments (questionnaires)
  assessment_create: "Completed a questionnaire",
  assessment_delete: "Deleted a questionnaire",
  // People / relationships
  member_create: "Added a person",
  member_update: "Updated a person",
  member_delete: "Removed a person",
  member_photo_set: "Updated a profile photo",
  member_photo_delete: "Removed a profile photo",
  relationship_create: "Added a relationship",
  relationship_delete: "Removed a relationship",
  // Sharing / connections
  connection_request: "Sent a connection request",
  connection_respond: "Responded to a connection request",
  connection_revoke: "Revoked a connection",
  link_propose: "Proposed a linked person",
  link_confirm: "Confirmed a linked person",
  link_remove: "Removed a linked person",
  share_create: "Shared a record",
  share_revoke: "Revoked a share",
  share_link_create: "Created a share link",
  share_link_revoke: "Revoked a share link",
  report_link_create: "Created a report link",
  report_link_revoke: "Revoked a report link",
  // Events on the calendar
  event_resolve: "Marked event done",
  // Journal / lifestyle
  journal_update: "Updated a journal entry",
  journal_delete: "Deleted a journal entry",
  social_history_update: "Updated lifestyle history",
  weight_goal_update: "Updated weight goal",
  weight_goal_delete: "Removed weight goal",
  // Newborn / cycles / other logs
  newborn_log_create: "Logged newborn activity",
  newborn_log_delete: "Deleted newborn entry",
  cycle_create: "Logged a cycle entry",
  cycle_delete: "Deleted a cycle entry",
  checkin_create: "Logged a check-in",
  checkin_delete: "Deleted a check-in",
  annotation_create: "Added a chart note",
  annotation_delete: "Removed a chart note",
  immunization_create: "Added an immunization",
  immunization_delete: "Removed an immunization",
  // Auth
  login: "Signed in",
  logout: "Signed out",
  password_change: "Changed password",
  email_change: "Changed email",
};

/**
 * Turn an audit action key into a patient-friendly label.
 *
 * Known write actions get an explicit sentence; anything unknown falls back to
 * snake_case → sentence-case ("supplement_reminder_set" → "Set supplement
 * reminder"). Verb tokens at the tail are moved to the front so the fallback
 * reads as an action ("_set" → "Set …", "_update" → "Updated …", etc.).
 */
export function humanAuditAction(action: string): string {
  const mapped = HUMAN_LABELS[action];
  if (mapped) return mapped;
  return snakeToSentence(action);
}

const VERB_MOVE: Record<string, string> = {
  set: "Set",
  update: "Updated",
  create: "Created",
  delete: "Deleted",
  remove: "Removed",
  add: "Added",
  read: "Read",
  log: "Logged",
  apply: "Applied",
  send: "Sent",
  revoke: "Revoked",
  resolve: "Resolved",
  reject: "Rejected",
  confirm: "Confirmed",
  respond: "Responded to",
  request: "Requested",
  propose: "Proposed",
  view: "Viewed",
  parse: "Parsed",
  access: "Accessed",
  activate: "Activated",
  deactivate: "Deactivated",
};

function snakeToSentence(action: string): string {
  const parts = action.split("_").filter(Boolean);
  if (parts.length === 0) return action;
  // If the tail is a verb we know, front it: "supplement_reminder_set" → "Set supplement reminder".
  const tail = parts[parts.length - 1].toLowerCase();
  const verb = VERB_MOVE[tail];
  if (verb && parts.length > 1) {
    const rest = parts.slice(0, -1).join(" ");
    return `${verb} ${rest}`;
  }
  // Otherwise just Sentence-case the whole thing.
  const joined = parts.join(" ");
  return joined.charAt(0).toUpperCase() + joined.slice(1);
}

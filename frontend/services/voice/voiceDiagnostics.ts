type DiagnosticValue = string | number | boolean | null | undefined;

/** Temporary Redmi voice triage. Never pass transcripts, reply text, tokens, or audio. */
export function voiceDiagnostic(
  event: string,
  fields: Record<string, DiagnosticValue> = {},
): void {
  if (process.env.NODE_ENV === 'test') return;
  console.warn(`[ELVYN_VOICE_DIAG] ${JSON.stringify({
    event,
    timestamp: new Date().toISOString(),
    ...fields,
  })}`);
}

export function diagnosticErrorName(error: unknown): string {
  return error instanceof Error ? error.name : 'NonError';
}

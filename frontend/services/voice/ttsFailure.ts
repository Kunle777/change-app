/**
 * User-facing Gemini TTS failure messages. Single source of truth for
 * failure classification: the service emits these exact constants and
 * screens classify them with describeTtsFailure, so edit them together.
 * Kept in this dependency-free module so tests and screens can import
 * them without pulling in the audio service.
 */
export const GEMINI_TTS_RATE_LIMITED_MESSAGE =
  'Gemini voice is temporarily rate-limited. Please try again in a little while. Your provider selection has not changed.';
export const GEMINI_TTS_STREAM_FAILED_MESSAGE =
  'Gemini audio playback failed before streaming started. Check your connection or try again shortly.';
export const GEMINI_TTS_PLAYBACK_INTERRUPTED_MESSAGE =
  'Gemini audio playback was interrupted before the reply finished.';
export const GEMINI_TTS_START_TIMEOUT_MESSAGE =
  'Gemini audio could not start playing. Try Device Voice instead.';

/** Best-effort signal: native players sometimes embed the HTTP status. */
const UPSTREAM_RATE_LIMIT_HINT = /(^|[^0-9])429([^0-9]|$)/i;

export function isUpstreamRateLimitHint(playerError: string): boolean {
  return UPSTREAM_RATE_LIMIT_HINT.test(playerError);
}

export type TtsFailureKind =
  | 'rate-limited'
  | 'stream-failed'
  | 'playback-interrupted'
  | 'generic';

export interface TtsFailurePresentation {
  kind: TtsFailureKind;
  title: string;
  body: string;
}

const SELECTION_UNCHANGED = 'Your selected provider has not changed.';

/**
 * Maps a Gemini TTS failure message to the alert the user should see.
 * Matches on the service's exact message constants — never on substrings —
 * so wording drift fails closed into the generic presentation.
 */
export function describeTtsFailure(message: string | null | undefined): TtsFailurePresentation {
  if (message === GEMINI_TTS_RATE_LIMITED_MESSAGE) {
    return {
      kind: 'rate-limited',
      title: 'Gemini voice is rate-limited',
      body: message,
    };
  }
  if (message === GEMINI_TTS_STREAM_FAILED_MESSAGE
    || message === GEMINI_TTS_START_TIMEOUT_MESSAGE) {
    return {
      kind: 'stream-failed',
      title: 'Gemini voice stream failed',
      body: `${message} ${SELECTION_UNCHANGED}`,
    };
  }
  if (message === GEMINI_TTS_PLAYBACK_INTERRUPTED_MESSAGE) {
    return {
      kind: 'playback-interrupted',
      title: 'Gemini voice playback interrupted',
      body: `${message} ${SELECTION_UNCHANGED}`,
    };
  }
  return {
    kind: 'generic',
    title: 'Gemini TTS is unavailable',
    body: message || 'You can switch back to Device Voice. Your selected provider will not change unless you choose.',
  };
}

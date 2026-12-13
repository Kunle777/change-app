import {
  GEMINI_TTS_PLAYBACK_INTERRUPTED_MESSAGE,
  GEMINI_TTS_RATE_LIMITED_MESSAGE,
  GEMINI_TTS_START_TIMEOUT_MESSAGE,
  GEMINI_TTS_STREAM_FAILED_MESSAGE,
  describeTtsFailure,
} from './ttsFailure';

describe('describeTtsFailure', () => {
  it('presents rate limiting as temporary with selection unchanged', () => {
    const failure = describeTtsFailure(GEMINI_TTS_RATE_LIMITED_MESSAGE);

    expect(failure.kind).toBe('rate-limited');
    expect(failure.title).toContain('rate-limited');
    expect(failure.body).toBe(GEMINI_TTS_RATE_LIMITED_MESSAGE);
    expect(failure.body).not.toContain('unavailable');
  });

  it('presents a stream that never started distinctly', () => {
    const failure = describeTtsFailure(GEMINI_TTS_STREAM_FAILED_MESSAGE);

    expect(failure.kind).toBe('stream-failed');
    expect(failure.title).toContain('stream failed');
    expect(failure.body).toContain('has not changed');
  });

  it('treats a start timeout as a stream failure', () => {
    const failure = describeTtsFailure(GEMINI_TTS_START_TIMEOUT_MESSAGE);

    expect(failure.kind).toBe('stream-failed');
  });

  it('presents mid-playback interruption distinctly', () => {
    const failure = describeTtsFailure(GEMINI_TTS_PLAYBACK_INTERRUPTED_MESSAGE);

    expect(failure.kind).toBe('playback-interrupted');
    expect(failure.title).toContain('interrupted');
  });

  it('falls closed to the generic presentation for unknown errors', () => {
    const failure = describeTtsFailure('Something unexpected happened.');

    expect(failure.kind).toBe('generic');
    expect(failure.title).toBe('Gemini TTS is unavailable');
    expect(failure.body).toContain('Something unexpected happened.');
  });

  it('falls closed when the message is missing', () => {
    for (const missing of [null, undefined, '']) {
      const failure = describeTtsFailure(missing);

      expect(failure.kind).toBe('generic');
      expect(failure.body).toContain('will not change unless you choose');
    }
  });

  it('does not match on substrings of the canonical messages', () => {
    const failure = describeTtsFailure('prefix ' + GEMINI_TTS_RATE_LIMITED_MESSAGE);

    expect(failure.kind).toBe('generic');
  });
});

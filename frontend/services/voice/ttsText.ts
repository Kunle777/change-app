/**
 * Pure text helpers for speech. Model replies are rendered with bullets
 * and **bold** (see FormattedText); these must be heard as plain words,
 * never as spoken punctuation or markup.
 */

/** Strips markdown-ish formatting so replies sound natural when spoken. */
export function speakableText(raw: string): string {
  return raw
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    // Memory citations ([1], [2]) point at the on-screen source cards;
    // spoken replies drop the markers and keep the words.
    .replace(/\[(\d{1,3})\]/g, '')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/^\s*>\s?/gm, '')
    .replace(/^\s*[-*•]\s+/gm, '')
    .replace(/^\s*\d+[.)]\s+/gm, '')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/__([^_]+)__/g, '$1')
    .replace(/(^|[\s(])[*_]([^*_]+)[*_](?=[\s).,!?;:]|$)/g, '$1$2')
    .replace(/[ \t]+/g, ' ')
    .replace(/ *\n */g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

const CONCISE_MIN_SENTENCES = 4;
const CONCISE_MIN_LENGTH = 450;

/** Greeting openers, dropped only as the first sentence of a long reply. */
const GREETING_OPENER = /^(hi|hello|hey|good morning|good afternoon|good evening)\b/i;
/** Generic closers that carry no advice, facts, or commitments. */
const GENERIC_CLOSER = /^(let me know|feel free|don't hesitate|do not hesitate|hope this helps|happy to help|just ask|just say the word)\b/i;
/** References to on-screen cards a listener cannot see. */
const CARD_REFERENCE = /card (below|above)/i;
/** Model meta-talk, never coaching content. */
const MODEL_META = /\bas an ai\b/i;

function isFillerSentence(sentence: string, index: number): boolean {
  // Dates, times, and quantities always stay, whatever else matches.
  if (/\d/.test(sentence)) return false;
  if (CARD_REFERENCE.test(sentence) || MODEL_META.test(sentence)) return true;
  if (GENERIC_CLOSER.test(sentence)) return true;
  return index === 0 && GREETING_OPENER.test(sentence) && sentence.length < 120;
}

/**
 * Extractive spoken shortening for the auto-speak path. Returns an
 * order-preserving subset of the input's own sentences, dropping only
 * generic filler (greetings, generic closers, card references, model
 * meta-talk). Short replies pass through byte-identical; nothing is
 * reworded, so no fact can be invented and no advice altered — at most
 * filler is omitted. Operates on speakable text (markdown already
 * stripped); the written reply is never modified. Never truncates.
 */
export function conciseSpokenText(speakable: string): string {
  const clean = speakable.replace(/\s+/g, ' ').trim();
  if (!clean) return '';
  const sentences = clean.match(/[^.!?]+[.!?]+|\S[^.!?]*$/g) ?? [clean];
  const trimmed = sentences.map((sentence) => sentence.trim()).filter(Boolean);
  if (trimmed.length < CONCISE_MIN_SENTENCES || clean.length < CONCISE_MIN_LENGTH) {
    return speakable;
  }
  const kept = trimmed.filter((sentence, index) => !isFillerSentence(sentence, index));
  if (kept.length === trimmed.length || kept.length === 0) return speakable;
  return kept.join(' ');
}

/**
 * Splits speakable text into chunks no longer than maxLength, packing
 * whole sentences together and hard-splitting only overlong sentences.
 * Providers cap utterance length (Android included), so long replies
 * are spoken chunk by chunk.
 */
export function chunkSpeakableText(text: string, maxLength: number): string[] {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (!clean) return [];
  if (clean.length <= maxLength) return [clean];
  const sentences = clean.match(/[^.!?]+[.!?]+|\S[^.!?]*$/g) ?? [clean];
  const chunks: string[] = [];
  let current = '';
  const flush = () => {
    if (current) {
      chunks.push(current);
      current = '';
    }
  };
  for (const sentence of sentences) {
    const piece = sentence.trim();
    if (!piece) continue;
    if (piece.length > maxLength) {
      flush();
      for (let i = 0; i < piece.length; i += maxLength) {
        const hard = piece.slice(i, i + maxLength).trim();
        if (hard) chunks.push(hard);
      }
      continue;
    }
    const next = current ? `${current} ${piece}` : piece;
    if (next.length <= maxLength) {
      current = next;
    } else {
      flush();
      current = piece;
    }
  }
  flush();
  return chunks;
}

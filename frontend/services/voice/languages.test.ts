import {
  DEFAULT_RECOGNITION_LOCALE,
  languageSubtitle,
  pickEnglishLocale,
  resolveRecognitionLocale,
  ttsLanguagesFor,
} from './languages';
import type { SpeechCapabilities, TtsCapabilities } from './types';

function sttCaps(overrides: Partial<SpeechCapabilities> = {}): SpeechCapabilities {
  return {
    locales: ['en-NG', 'en-GB', 'en-US', 'fr-FR'],
    installedLocales: ['en-US'],
    supportsLocaleSelection: true,
    supportsLanguageDetection: true,
    supportsCodeSwitching: false,
    streaming: false,
    processing: 'mixed',
    services: ['com.google.android.as'],
    ...overrides,
  };
}

function ttsCaps(overrides: Partial<TtsCapabilities> = {}): TtsCapabilities {
  return {
    languages: ['en-NG', 'en-US'],
    hasEnglishVoice: true,
    hasPidginVoice: false,
    pauseResume: false,
    processing: 'mixed',
    ...overrides,
  };
}

describe('pickEnglishLocale', () => {
  it('prefers Nigerian English, then British, then American', () => {
    expect(pickEnglishLocale(['en-US', 'en-GB', 'en-NG'])).toBe('en-NG');
    expect(pickEnglishLocale(['en-US', 'en-GB'])).toBe('en-GB');
    expect(pickEnglishLocale(['fr-FR', 'en-US'])).toBe('en-US');
  });

  it('takes any English variant before giving up', () => {
    expect(pickEnglishLocale(['fr-FR', 'en-AU'])).toBe('en-AU');
  });

  it('falls back to the default when no English locale is reported', () => {
    expect(pickEnglishLocale(['fr-FR'])).toBe(DEFAULT_RECOGNITION_LOCALE);
    expect(pickEnglishLocale([])).toBe(DEFAULT_RECOGNITION_LOCALE);
  });
});

describe('resolveRecognitionLocale', () => {
  it('resolves English exactly to the best locale', () => {
    expect(resolveRecognitionLocale('english', sttCaps())).toEqual({
      locale: 'en-NG',
      exact: true,
      detectLanguage: false,
    });
  });

  it('resolves Pidgin to English and marks it inexact', () => {
    const resolved = resolveRecognitionLocale('pidgin', sttCaps());
    expect(resolved.locale).toBe('en-NG');
    expect(resolved.exact).toBe(false);
    expect(resolved.detectLanguage).toBe(false);
  });

  it('enables detection for follow-me with English candidates only', () => {
    expect(resolveRecognitionLocale('follow-me', sttCaps())).toEqual({
      locale: 'en-NG',
      exact: true,
      detectLanguage: true,
      allowedLanguages: ['en-NG', 'en-GB', 'en-US'],
    });
  });

  it('keeps follow-me honest when detection is unavailable', () => {
    const resolved = resolveRecognitionLocale(
      'follow-me',
      sttCaps({ supportsLanguageDetection: false }),
    );
    expect(resolved).toEqual({ locale: 'en-NG', exact: true, detectLanguage: false });
  });

  it('uses the default locale when selection is unsupported', () => {
    const resolved = resolveRecognitionLocale(
      'english',
      sttCaps({ supportsLocaleSelection: false, locales: [] }),
    );
    expect(resolved.locale).toBe(DEFAULT_RECOGNITION_LOCALE);
  });
});

describe('ttsLanguagesFor', () => {
  it('shares one voice order across modes until a Pidgin voice exists', () => {
    expect(ttsLanguagesFor('pidgin')).toEqual(ttsLanguagesFor('english'));
    expect(ttsLanguagesFor('follow-me')).toEqual(ttsLanguagesFor('english'));
  });
});

describe('languageSubtitle', () => {
  it('never claims support while capabilities are loading', () => {
    expect(languageSubtitle('english', null, ttsCaps())).toBe('Checking this device…');
    expect(languageSubtitle('pidgin', sttCaps(), null)).toBe('Checking this device…');
  });

  it('reports English support honestly', () => {
    expect(languageSubtitle('english', sttCaps(), ttsCaps())).toBe('Fully supported');
    expect(
      languageSubtitle('english', sttCaps(), ttsCaps({ hasEnglishVoice: false })),
    ).toBe('No English voice installed');
  });

  it('discloses the Pidgin fallback', () => {
    expect(languageSubtitle('pidgin', sttCaps(), ttsCaps())).toBe(
      'Falls back to English speech for now',
    );
    expect(
      languageSubtitle('pidgin', sttCaps(), ttsCaps({ hasPidginVoice: true })),
    ).toBe('Pidgin voice installed');
  });

  it('describes follow-me from real detection support', () => {
    expect(languageSubtitle('follow-me', sttCaps(), ttsCaps())).toBe('Follows your English speech');
    expect(
      languageSubtitle('follow-me', sttCaps({ supportsLanguageDetection: false }), ttsCaps()),
    ).toBe('Follows English speech only');
  });
});

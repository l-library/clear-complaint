export const CONSULTATION_TEXT_LIMIT = 500

// Match Python str.strip() at the request boundary (not ECMAScript's BOM trimming).
export function trimConsultationText(text: string) {
  return text.replace(/^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/gu, '')
}

export function consultationTextLength(text: string) {
  return Array.from(trimConsultationText(text)).length
}

export const CONSULTATION_TOO_LONG = `请将内容缩短到 ${CONSULTATION_TEXT_LIMIT} 字以内。`

import type { ProviderType } from '../types/api'

// Where a configured model is described on its provider's own site (price,
// context window, settings -- so you can check it still exists). Verified
// 2026-12-16:
// - OpenRouter: openrouter.ai/<author>/<slug> is one page per model id (the
//   catalog's own ids, ":free"-style variants included); unknown id -> 404.
// - Gemini: ai.google.dev/gemini-api/docs/models/<id> is one page per model
//   (redirects to aistudio.google.com/docs/models/<id>); unknown id -> 404.
// - FAL: "fal-ai/..." ids are FAL's own app endpoints (fal.ai/models/<id>);
//   every other FAL id is an OpenRouter vision-gateway model id.
// - Mistral: docs pages use their own slugs (e.g. `mistral-medium-3-1-25-08`),
//   not the API ids/`-latest` aliases, so the best stable target is the
//   models overview.
const OPENROUTER_BASE = 'https://openrouter.ai/'
const GEMINI_DOCS_BASE = 'https://ai.google.dev/gemini-api/docs/models/'
const FAL_BASE = 'https://fal.ai/models/'
const MISTRAL_MODELS_URL = 'https://docs.mistral.ai/models'

function encodePath(modelId: string): string {
  return modelId
    .split('/')
    .map((segment) => encodeURIComponent(segment).replace(/%3A/gi, ':'))
    .join('/')
}

export function modelPageUrl(providerType: ProviderType, modelId: string | null | undefined): string | null {
  const id = modelId?.trim()
  if (!id) return null
  switch (providerType) {
    case 'openrouter':
      return OPENROUTER_BASE + encodePath(id)
    case 'gemini':
      return GEMINI_DOCS_BASE + encodePath(id.replace(/^models\//, ''))
    case 'fal':
      return (id.startsWith('fal-ai/') ? FAL_BASE : OPENROUTER_BASE) + encodePath(id)
    case 'mistral':
      return MISTRAL_MODELS_URL
    default:
      return null
  }
}

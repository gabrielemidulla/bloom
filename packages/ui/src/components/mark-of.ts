/**
 * The marks a model, or the cloud provider that serves it, may be shown
 * with: a family's or a maker's (NVIDIA makes models too), and Hugging
 * Face's for an open-weight model whose maker has none, which the catalog
 * names as its default `logo`, and Civitai's for a checkpoint added from
 * there. Any other `logo`, such as `cloud` for a provider without a mark,
 * shows a letter.
 */
export const MAKER_MARKS = [
  'alibaba',
  'anthropic',
  'bfl',
  'bytedance',
  'civitai',
  'gemini',
  'google',
  'huggingface',
  'modal',
  'nomic',
  'nvidia',
  'openai',
  'openrouter',
  'qwen',
  'runpod',
  'stability',
] as const;

export type MakerMark = (typeof MAKER_MARKS)[number];

/** What `ModelMark` needs of a catalog model, a slot's or a provider. */
export interface MarkModel {
  /** The catalog's or the API's `logo`: a mark's name, or anything else. */
  logo?: string | null;
  maker?: {name: string} | null;
  name?: string;
}

/** A model's mark, or the letter that stands in for one. */
export type MarkFace = {mark: MakerMark} | {letter: string};

/**
 * The mark the data names, if it is a maker's; else the first letter of
 * the maker's name, or of the model's, so no one is given a mark that is
 * not theirs.
 */
export function markOf(model: MarkModel): MarkFace {
  const logo = model.logo ?? '';
  if ((MAKER_MARKS as readonly string[]).includes(logo)) {
    return {mark: logo as MakerMark};
  }
  const name = model.maker?.name || model.name || '';
  return {letter: (/[\p{L}\p{N}]/u.exec(name)?.[0] ?? '').toUpperCase()};
}

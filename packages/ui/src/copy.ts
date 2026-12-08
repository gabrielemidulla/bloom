/**
 * Copies text to the clipboard. On plain http a browser has no
 * `navigator.clipboard`, and a sandboxed frame may be refused it: both fall
 * back on the older way. Throws when that is refused too.
 */
export async function copyText(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.append(area);
    area.select();
    const copied = document.execCommand('copy');
    area.remove();
    if (!copied) throw new Error('Copying is not allowed here.');
  }
}

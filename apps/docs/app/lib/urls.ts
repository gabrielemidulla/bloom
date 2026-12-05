/** The markdown twin of a page URL: "/" is "/index.md", "/a/b" is "/a/b.md". */
export function markdownUrl(url: string): string {
  return url === '/' ? '/index.md' : `${url}.md`;
}

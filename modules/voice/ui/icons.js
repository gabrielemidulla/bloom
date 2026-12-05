/**
 * @fileoverview The few line icons Voice uses, drawn on a 24-unit grid with
 * the stroke of the dashboard's icons.
 */

const PATHS = {
  mic:
    'M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z' +
    'M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21',
  upload: 'M12 15V4M7 9l5-5 5 5M5 15v4h14v-4',
  play: 'M8 5.5v13l10-6.5z',
  pause: 'M8.5 5.5v13M15.5 5.5v13',
  stop: 'M7.5 7.5h9v9h-9z',
  speaker:
    'M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z' +
    'M15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11',
  trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3',
  back: 'M15 5l-7 7 7 7',
};

/**
 * Returns an icon as an inline SVG element.
 * @param {string} name A key of `PATHS`.
 * @return {!SVGSVGElement}
 */
export function icon(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.classList.add('icon');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', PATHS[name]);
  svg.append(path);
  return svg;
}

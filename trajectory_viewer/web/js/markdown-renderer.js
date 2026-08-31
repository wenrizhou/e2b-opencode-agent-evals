import DOMPurify from '../assets/vendor/purify.es.js';
import {marked} from '../assets/vendor/marked.esm.js';

const ALLOWED_TAGS = [
  'a', 'blockquote', 'br', 'code', 'del', 'em', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'hr', 'li', 'ol', 'p', 'pre', 'strong', 'table', 'tbody', 'td', 'th', 'thead', 'tr', 'ul',
];

const SANITIZE_OPTIONS = {
  ALLOWED_TAGS,
  ALLOWED_ATTR: ['align', 'href', 'start', 'title'],
  ALLOW_ARIA_ATTR: false,
  ALLOW_DATA_ATTR: false,
  RETURN_DOM_FRAGMENT: true,
};

const MARKED_OPTIONS = {
  async: false,
  breaks: true,
  gfm: true,
};

function hardenLinks(fragment) {
  fragment.querySelectorAll('a[href]').forEach(link => {
    const href = link.getAttribute('href') || '';
    if (/^(https?:|mailto:)/i.test(href)) {
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
    }
  });
}

export function renderMarkdown(target, value) {
  if (!target) return;
  const source = String(value ?? '');

  try {
    const parsed = marked.parse(source, MARKED_OPTIONS);
    const fragment = DOMPurify.sanitize(parsed, SANITIZE_OPTIONS);
    hardenLinks(fragment);
    target.replaceChildren(fragment);
  } catch (error) {
    // A malformed reply must never prevent the rest of the comparison page rendering.
    target.textContent = source;
    target.dataset.markdownError = error instanceof Error ? error.message : String(error);
  }
}

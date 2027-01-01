import { readFileSync } from 'node:fs';
import { compileArchitecture } from '../vendor/archify/renderers/architecture/architecture-compiler.mjs';
import { compileErd } from '../vendor/archify/renderers/erd/render-erd.mjs';
import { registerLocale } from '../vendor/archify/renderers/shared/i18n.mjs';

const MAX_REPAIR_ROUNDS = 8;
const SUPPORTED_LANGUAGES = new Set(['vi', 'en']);
const VI_TRANSLATIONS = Object.freeze({
  'legend.title': 'Chú giải',
  'legend.architecture.frontend': 'Giao diện',
  'legend.architecture.backend': 'Máy chủ',
  'legend.architecture.database': 'Cơ sở dữ liệu',
  'legend.architecture.cloud': 'Đám mây',
  'legend.architecture.security': 'Bảo mật',
  'legend.architecture.messagebus': 'Bus thông điệp',
  'legend.architecture.external': 'Bên ngoài',
  'legend.erd.pk': 'Khóa chính',
  'legend.erd.fk': 'Khóa ngoại',
  'legend.erd.uk': 'Khóa duy nhất',
  'legend.erd.one': 'Một',
  'legend.erd.many': 'Nhiều',
  'legend.erd.optional': 'Tùy chọn',
});
const OVERFLOW_CODES = new Set([
  'architecture/component-label-overflow',
  'architecture/component-detail-overflow',
  'architecture/connection-label-overflow',
  'erd/header-text-capacity',
  'erd/attribute-text-capacity',
  'erd/relationship-label-overflow',
]);
const xml = (value) => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&apos;');

function shorten(value, ratio) {
  if (typeof value !== 'string' || value.length < 3) return null;
  const target = Math.max(2, Math.min(value.length - 1, Math.floor(value.length * Math.max(0.05, Math.min(0.9, ratio * 0.82)))));
  let end = value.lastIndexOf(' ', target);
  if (end < target * 0.55) end = target;
  return `${value.slice(0, end).trimEnd()}…`;
}

function repair(candidate, diagnostics, titles) {
  let changed = false;
  for (const diagnostic of diagnostics) {
    if (!OVERFLOW_CODES.has(diagnostic.code)) continue;
    const evidence = diagnostic.evidence || {};
    const subject = diagnostic.subject || {};
    let ratio = 0.5;
    let text = evidence.text || evidence.label;
    if (Number.isFinite(evidence.availableWidthPx) && Number.isFinite(evidence.requiredWidthPx)) {
      ratio = evidence.availableWidthPx / evidence.requiredWidthPx;
    } else if (Number.isFinite(evidence.availableWidth) && Number.isFinite(evidence.requiredEntityWidth)) {
      ratio = evidence.availableWidth / evidence.requiredEntityWidth;
    } else if (Number.isFinite(evidence.availableTextWidth) && Number.isFinite(evidence.requiredTextWidth)) {
      ratio = evidence.availableTextWidth / evidence.requiredTextWidth;
    }

    if (candidate.diagram_type === 'architecture') {
      const component = candidate.components?.find((entry) => entry.id === subject.nodeId);
      const connection = candidate.connections?.find((entry) => entry.id === subject.connectionId);
      if (component) {
        if (diagnostic.code.includes('detail')) text = component.detail;
        else text = component.label;
        const value = shorten(text, ratio);
        if (value) {
          titles.set(value, text);
          if (diagnostic.code.includes('detail')) component.detail = value;
          else component.label = value;
          changed = true;
        }
      } else if (connection) {
        text = connection.label;
        const value = shorten(text, ratio);
        if (value) { titles.set(value, text); connection.label = value; changed = true; }
      }
    } else {
      const entity = candidate.entities?.find((entry) => entry.id === subject.entityId);
      if (diagnostic.code === 'erd/header-text-capacity' && entity) {
        text = entity.label;
        const value = shorten(text, ratio);
        if (value) { titles.set(value, text); entity.label = value; changed = true; }
      } else if (diagnostic.code === 'erd/attribute-text-capacity' && entity) {
        const attribute = entity.attributes?.[subject.attributeIndex];
        if (attribute) {
          const fields = ['name', 'type'];
          for (const field of fields) {
            const value = shorten(attribute[field], ratio);
            if (value) { titles.set(value, attribute[field]); attribute[field] = value; changed = true; }
          }
        }
      } else {
        const relationship = candidate.relationships?.find((entry) => entry.id === subject.relationshipId);
        if (relationship) {
          text = relationship.label;
          const value = shorten(text, ratio);
          if (value) { titles.set(value, text); relationship.label = value; changed = true; }
        }
      }
    }
  }
  return changed;
}

function compile(candidate) {
  if (candidate.diagram_type === 'architecture') {
    const renderer = compileArchitecture(candidate);
    renderer.validateArchitecture();
    return renderer.renderSvg();
  }
  if (candidate.diagram_type === 'erd') {
    const renderer = compileErd(candidate, { template: '', sourceEvidence: null });
    renderer.validate();
    return renderer.renderSvg();
  }
  throw new Error('unsupported diagram type');
}

function localize(candidate) {
  const language = candidate.meta?.locale ?? 'en';
  if (!SUPPORTED_LANGUAGES.has(language)) {
    const failure = new Error('unsupported diagram language');
    failure.code = 'diagram_failed';
    throw failure;
  }
  registerLocale(language, language === 'vi' ? VI_TRANSLATIONS : undefined);
  return candidate;
}

function renderWithRepair(candidate) {
  const titles = new Map();
  const complex = Buffer.byteLength(JSON.stringify(candidate)) > 64 * 1024
    || candidate.components?.length >= 20 && candidate.connections?.length >= 40
    || candidate.entities?.length >= 30
      && candidate.entities.reduce((count, entity) => count + (entity.attributes?.length || 0), 0) >= 1200;
  for (let round = 0; round <= MAX_REPAIR_ROUNDS; round += 1) {
    try {
      let svg = compile(candidate);
      for (const [display, full] of titles) {
        const rendered = xml(display);
        svg = svg.replaceAll(`>${rendered}</text>`, `><title>${xml(full)}</title>${rendered}</text>`);
      }
      return svg;
    } catch (error) {
      const diagnostics = error?.archifyDiagnostics || [];
      if (round === MAX_REPAIR_ROUNDS || !repair(candidate, diagnostics, titles)) {
        const code = complex ? 'diagram_too_large' : 'diagram_failed';
        const failure = new Error(code);
        failure.code = code;
        throw failure;
      }
    }
  }
  throw new Error('diagram_failed');
}

const darkTheme = readFileSync(new URL('../vendor/archify/theme-dark.css', import.meta.url), 'utf8');

try {
  const candidate = localize(JSON.parse(readFileSync(0, 'utf8')));
  const svg = renderWithRepair(candidate);
  const style = `${darkTheme}
  :root{font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
  html,body{margin:0;min-height:100%;background:transparent;color:var(--text)}
  main{overflow:auto;padding:1rem;background:transparent}
  svg{display:block;max-width:100%;height:auto;margin:auto;font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
`;
  const html = `<!doctype html><html data-theme="dark"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>${style}</style></head><body><main>${svg}</main></body></html>`;
  if (Buffer.byteLength(html) > 2 * 1024 * 1024) throw Object.assign(new Error('diagram_too_large'), { code: 'diagram_too_large' });
  process.stdout.write(html);
} catch (error) {
  process.stdout.write(error?.code === 'diagram_too_large' ? 'diagram_too_large' : 'diagram_failed');
  process.exitCode = 1;
}

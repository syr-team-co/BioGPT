import type { ExecutionActionOutputFile as Output } from './BioLabTypes';

export type TaskTab = 'results' | 'plan' | 'activity';
export type FigureGroup = { stem: string; image?: Output; pdf?: Output };

export function groupResults(files: Output[]) {
  const figures: FigureGroup[] = [];
  const reports: Output[] = [];
  const tables: Output[] = [];
  const scripts: Output[] = [];
  const images = new Map<string, FigureGroup>();
  const pdfs: Output[] = [];
  for (const file of files) {
    const path = file.path.replace(/\\/g, '/');
    const stem = path.replace(/\.[^./]+$/, '');
    if (/\.(png|jpe?g|webp|gif)$/i.test(path)) {
      const group = { stem, image: file };
      figures.push(group);
      if (!images.has(stem)) images.set(stem, group);
    } else if (/\.pdf$/i.test(path)) pdfs.push(file);
    else if (/\.(docx?|md|html?|pptx?|txt)$/i.test(path)) reports.push(file);
    else if (/\.(csv|tsv|xlsx?|parquet)(\.gz)?$/i.test(path)) tables.push(file);
    else if (/\.(r|py|sh|rmd|qmd|ipynb|jl|sql)$/i.test(path)) scripts.push(file);
  }
  // Pair only siblings, never files in different directories or different Runs.
  for (const pdf of pdfs) {
    const stem = pdf.path.replace(/\\/g, '/').slice(0, -4);
    const pair = images.get(stem);
    if (pair && !pair.pdf) pair.pdf = pdf;
    else if (/(^|\/)(figures?|plots?)\//i.test(stem)) figures.push({ stem, pdf });
    else reports.push(pdf);
  }
  return { figures, reports, tables, scripts };
}

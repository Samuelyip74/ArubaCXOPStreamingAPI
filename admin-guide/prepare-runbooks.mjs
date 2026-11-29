import {mkdir, readFile, writeFile} from 'node:fs/promises';

// Include the release's operator procedures alongside the task-oriented chapters.
const destination = new URL('./docs/runbooks/', import.meta.url);
await mkdir(destination, {recursive: true});
for (const file of ['Deploy.md', 'Runtime.md', 'Backup.md']) {
  const source = await readFile(new URL('../' + file, import.meta.url), 'utf8');
  const content = source.replace(
    /\[([^\]]+)\]\((README\.md|deploy\/(?:ha\/README|RUNBOOK)\.md)(?:#[^)]+)?\)/g,
    (_, label, path) => label + ' (see `' + path + '` in the installed checkout)',
  );
  await writeFile(new URL(file, destination), content);
}

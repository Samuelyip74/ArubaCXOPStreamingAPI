import {mkdir, readdir, readFile, rm, writeFile} from 'node:fs/promises';
import {dirname, extname, join} from 'node:path';
import {fileURLToPath} from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const generated = fileURLToPath(new URL('./docs/runbooks/', import.meta.url));

// This directory is generated exclusively by this build. Drop obsolete entries on rebuild.
await rm(generated, {recursive: true, force: true});

async function emit(relativePath, content) {
  const target = join(generated, relativePath);
  await mkdir(dirname(target), {recursive: true});
  // Keep chapter navigation visible when a reader opens a linked manual or history entry.
  const frontMatter = 'displayed_sidebar: administrator\n';
  const page = /^---\r?\n/.test(content)
    ? content.replace(/^---\r?\n/, '---\n' + frontMatter)
    : '---\n' + frontMatter + '---\n\n' + content;
  await writeFile(target, page);
}

for (const file of ['README.md', 'Deploy.md', 'Runtime.md', 'Backup.md', 'deploy/RUNBOOK.md', 'deploy/ha/README.md']) {
  let content = await readFile(join(root, file), 'utf8');
  content = content.replaceAll('](admin-guide/docs/firewall-ports.md)', '](../firewall-ports.md)');
  content = content.replaceAll('](admin-guide/docs/getting-started.md)', '](../getting-started.md)');
  content = content.replaceAll('](admin-guide/docs/upgrades.md)', '](../upgrades.md)');
  if (file === 'README.md') {
    // Source/configuration links identify files in the installed checkout.
    // Keep the guide-to-guide links and their heading anchors navigable offline.
    content = content.replace(/\[([^\]]+)\]\(([^):#\s]+)\)/g, (original, label, path) =>
      path.endsWith('.md') ? original : label + ' (`' + path + '`)');
  }
  await emit(file, content);
  if (file === 'Deploy.md') {
    // Render the actual release installation procedure at the public chapter URL.
    const start = content.indexOf('## 1. Prepare the VMs');
    const handover = content.indexOf('## 10. Operate and hand over');
    if (start < 0 || handover <= start) throw new Error('Review the installation chapter boundaries in Deploy.md');
    const intro = 'After completing [Getting Started](../getting-started.md), begin with **step 2** on both nodes. Complete steps 2 through 5, then select **6A / Prepare the application** for the commissioned Pacemaker cluster or **6B** for manual promotion. For hosts prepared independently, verify the prerequisites in step 1. Complete steps 7 through 9 to verify collection and establish recovery points. Run each command on the host specified in the procedure.';
    await emit('installation.md', '---\ntitle: Installation\nslug: /installation\n---\n\n' + intro + '\n\n' +
      content.slice(start, handover) + 'After commissioning, follow [service operations](../usage.md) and verify a [local](../local-backup.md) or [S3](../s3-backup.md) recovery point.\n');
  }
}

const notes = (await readdir(join(root, 'release-note'))).filter(name => extname(name) === '.md')
  .sort((a, b) => b.localeCompare(a, 'en', {numeric: true}));
const releaseIndex = ['# Production Release Notes', '', 'Review the entries in descending date order. Match the version and build to the deployed checkout before applying upgrade instructions. Entries marked unreleased describe pending changes.', ''];
for (const name of notes) {
  const content = await readFile(join(root, 'release-note', name), 'utf8');
  const title = content.match(/^# (.+)$/m)?.[1]?.trim() ?? name.slice(0, -3);
  const path = 'release-note/' + name;
  await emit(path, content);
  releaseIndex.push(`- [${title}](<${path}>)`);
}
await emit('releases.md', releaseIndex.join('\n') + '\n');

const days = [];
for (const name of await readdir(join(root, 'changelog'))) {
  const match = /^change-log-(\d{2})-(\d{2})-(\d{2})(?:\.md)?$/.exec(name);
  if (match) days.push({name, date: `20${match[3]}-${match[2]}-${match[1]}`});
}
days.sort((a, b) => b.date.localeCompare(a.date));
const changeIndex = ['# Change Log', '', 'Entries are grouped by project date (Asia/Singapore), most recent first. Select a date to review the changes recorded for that day.', ''];
for (const {name, date} of days) {
  const content = await readFile(join(root, 'changelog', name), 'utf8');
  const path = 'changelog/' + date + '.md';
  await emit(path, '# ' + date + '\n\n' + content);
  changeIndex.push(`- [${date}](${path})`);
}
await emit('changes.md', changeIndex.join('\n') + '\n');

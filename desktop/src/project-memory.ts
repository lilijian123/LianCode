export type ProjectMemory = {
  id: number | string;
  title: string;
  body: string;
  enabled: boolean | number;
  pinned: boolean | number;
  origin: 'sqlite' | 'file';
  read_only: boolean;
  source: string;
};

export function memoryReadOnly(row: ProjectMemory): boolean {
  return typeof row.id !== 'number' || row.origin === 'file' || Boolean(row.read_only);
}

export function memoryLabel(row: ProjectMemory): string {
  return memoryReadOnly(row) ? '项目文件 · 只读' : `SQLite · ${row.source}`;
}

/**
 * 条目完成事件到达时决定哪个版本应成为“当前图”。
 * 新生成且不在旧 versions 里的路径代表后端刚选中的新图，优先采用；
 * 否则保留用户已选版本（旧行为），没有用户选择时才跟随后端 selected。
 */
export function resolveMergedSelection({ existingSelected, existingVersions, incomingSelected }) {
  const selected = typeof incomingSelected === 'string' ? incomingSelected : '';
  const versions = Array.isArray(existingVersions) ? existingVersions : [];
  if (selected && !versions.includes(selected)) return selected;
  if (existingSelected) return existingSelected;
  return selected;
}

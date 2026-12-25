// The workspace listing as a tree of folders. A folder's rows are made when it is opened.

import type { DirEntry } from "../../api/types";

export interface TreeNode {
  path: string;
  name: string;
  isDir: boolean;
  /** 1 for the workspace's own entries. */
  level: number;
}

/** The entries of each folder by its path, folders first; "" is the workspace itself. */
export type Tree = ReadonlyMap<string, readonly TreeNode[]>;

const ROOT = "";

const parentOf = (path: string): string => {
  const cut = path.lastIndexOf("/");
  return cut === -1 ? ROOT : path.slice(0, cut);
};

const byName = (a: TreeNode, b: TreeNode): number =>
  Number(b.isDir) - Number(a.isDir) ||
  a.name.localeCompare(b.name, "en", { numeric: true, sensitivity: "base" }) ||
  (a.name < b.name ? -1 : 1);

/** A listing names every file. It may name the folders too; those it leaves out are implied. */
export function treeOf(entries: readonly DirEntry[]): Tree {
  const folders = new Map<string, TreeNode[]>([[ROOT, []]]);
  const seen = new Set<string>();

  const place = (path: string, isDir: boolean): void => {
    if (path === ROOT || seen.has(path)) return;
    seen.add(path);
    const parent = parentOf(path);
    place(parent, true);
    if (isDir) folders.set(path, []);
    folders.get(parent)?.push({
      path,
      name: path.slice(parent === ROOT ? 0 : parent.length + 1),
      isDir,
      level: path.split("/").length,
    });
  };

  // Folders first, so that a path listed as a folder is never taken for a file.
  for (const entry of entries) if (entry.is_dir) place(entry.path, true);
  for (const entry of entries) if (!entry.is_dir) place(entry.path, false);
  for (const children of folders.values()) children.sort(byName);
  return folders;
}

/** The rows on screen, top to bottom: the workspace's entries and those of every open folder. */
export function visibleRows(tree: Tree, open: ReadonlySet<string>): TreeNode[] {
  const rows: TreeNode[] = [];
  const walk = (folder: string): void => {
    for (const node of tree.get(folder) ?? []) {
      rows.push(node);
      if (node.isDir && open.has(node.path)) walk(node.path);
    }
  };
  walk(ROOT);
  return rows;
}

export const isFile = (tree: Tree, path: string): boolean =>
  (tree.get(parentOf(path)) ?? []).some((node) => node.path === path && !node.isDir);

/** The row of the folder that holds `path`, or -1 for an entry of the workspace itself. */
export const parentRow = (rows: readonly TreeNode[], path: string): number => {
  const parent = parentOf(path);
  return rows.findIndex((row) => row.path === parent);
};

import {useState} from 'react';
import type {MouseEvent} from 'react';
import {ChevronDown, ChevronRight, FolderOpen, MessageCircle, MoreHorizontal, Plus} from 'lucide-react';
import type {Task, Workspace} from './session';
import './workspace-tree.css';

export const FREE_PROJECT = '@free';

export function WorkspaceTree({workspace, project, task, disabled, select, projectMenu, taskMenu}: {
  workspace: Workspace | null;
  project: string;
  task: number | null;
  disabled: boolean;
  select: (project: string, task: number | null) => void;
  projectMenu: (event: MouseEvent, project: string) => void;
  taskMenu: (event: MouseEvent, task: Task) => void;
}) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  if (!workspace) return null;

  function conversations(path: string) {
    return workspace!.tasks.filter(item => item.project === path).map(item =>
      <div className="workspace-tree-row" key={item.id} onContextMenu={event => taskMenu(event, item)}>
        <button className={`task-row ${task === item.id ? 'selected' : ''}`} title={item.title}
          aria-current={task === item.id ? 'true' : undefined} disabled={disabled} onClick={() => select(path, item.id)}>
          <MessageCircle size={14}/><span>{item.title}</span>
        </button>
        <button type="button" className="icon-button workspace-tree-action" title="对话操作" aria-label={`${item.title} 的操作`}
          disabled={disabled} onClick={event => taskMenu(event, item)}><MoreHorizontal size={15}/></button>
      </div>);
  }

  return <>
    {workspace.projects.map(path => {
      const name = workspace.project_details?.[path]?.name ?? (path.split(/[\\/]/).filter(Boolean).at(-1) || path);
      const open = expanded[path] ?? path === project;
      return <div className="project-group" key={path}>
        <div className="workspace-tree-row" onContextMenu={event => projectMenu(event, path)}>
          <button className={`project-row ${path === project ? 'open' : ''}`} title={path} disabled={disabled}
            aria-expanded={open} onClick={() => {
              // An expanded but inactive project can be selected again after a failed switch.
              const activate = !open || path !== project;
              setExpanded(previous => ({...previous, [path]: activate}));
              if (activate) select(path, workspace.selected_conversations[path] ?? null);
            }}>
            {open ? <ChevronDown size={14}/> : <ChevronRight size={14}/>}<FolderOpen size={16}/><span>{name}</span>
          </button>
          <button type="button" className="icon-button workspace-tree-action" title="在此项目新建对话" aria-label={`新建 ${name} 的对话`}
            disabled={disabled} onClick={() => {setExpanded(previous => ({...previous, [path]: true})); select(path, null);}}><Plus size={15}/></button>
          <button type="button" className="icon-button workspace-tree-action" title="项目操作" aria-label={`${name} 的操作`}
            disabled={disabled} onClick={event => projectMenu(event, path)}><MoreHorizontal size={15}/></button>
        </div>
        {open && <div className="task-list">{conversations(path)}</div>}
      </div>;
    })}
    <div className="tree-heading workspace-free-heading">
      <MessageCircle size={14}/><h2>自由对话</h2>
      <button type="button" className="icon-button" title="新建自由对话" aria-label="新建自由对话"
        disabled={disabled} onClick={() => select(FREE_PROJECT, null)}><Plus size={15}/></button>
    </div>
    <div className="task-list workspace-free-list">{conversations(FREE_PROJECT)}</div>
  </>;
}

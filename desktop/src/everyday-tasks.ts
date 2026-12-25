const officeTasks = [
  {id:'word', title:'撰写 Word 文档', detail:'分节、列表和表格', prompt:'请用内置办公工具把以下材料整理成可编辑的 Word 文档（.docx），分节写清事实和待办，适当使用表格。材料不足先问我。'},
  {id:'slides', title:'制作 PPT', detail:'封面、内容页和讲者备注', prompt:'请用内置办公工具把材料做成可编辑的 PowerPoint（.pptx）。包含封面，每页讲清一件事，给内容页加简短的讲者备注。只有数字明确时才制作图表。'},
  {id:'briefing', title:'一稿两用', detail:'同时制作 Word 和 PPT', prompt:'请用内置办公工具把同一份材料做成可编辑的 Word 报告和 PowerPoint 简报，分别保存为新文件。两份材料的数字和结论要一致，缺少信息先问我。'},
] as const;

export const taskTemplates = {
  project: [
    {id:'review', title:'检查当前改动', detail:'风险、回归与缺失的测试', prompt:'检查当前工作区的 Git 改动，按严重程度列出有证据的问题、受影响的文件和缺失的测试。不要修改文件；没有发现问题也请说明检查范围。'},
    {id:'test', title:'运行项目测试', detail:'先找对命令，再看失败原因', prompt:'根据项目文档和配置找出最相关的测试，先说明测试范围。如需执行命令，请按当前权限调用工具。汇总实际通过和失败的结果，并区分代码失败与环境问题。不要自动修改代码。'},
    {id:'guide', title:'梳理项目结构', detail:'入口、主要模块与验证方式', prompt:'阅读项目 README 和关键入口，说明如何启动、主要模块如何协作，以及从哪里开始阅读。引用具体文件路径，不修改文件。'},
    ...officeTasks,
  ],
  free: [
    {id:'summary', title:'整理笔记', detail:'结论、待办与待确认事项', prompt:'整理我提供的笔记，输出主要结论、可执行的待办和待确认事项。只依据原文，不补造信息。'},
    {id:'plan', title:'拆解任务', detail:'明确下一步与验收标准', prompt:'把我提供的目标拆成按顺序执行的可验证任务，标出依赖、优先级和每步完成标准。缺少的信息请单独列出。'},
    {id:'polish', title:'润色草稿', detail:'保持原意，去掉重复', prompt:'润色我提供的草稿，保持语气和原意，去掉重复与含糊表述。不要添加未经确认的事实。'},
    ...officeTasks,
  ],
} as const;

export type TaskTemplate = (typeof taskTemplates)[keyof typeof taskTemplates][number];

export function starterChoices(scope: keyof typeof taskTemplates) {
  const all = taskTemplates[scope];
  const primaryIds: string[] = scope === 'project' ? ['review', 'test', 'guide'] : ['summary', 'word', 'slides'];
  return {primary: all.filter(item => primaryIds.includes(item.id)), more: all.filter(item => !primaryIds.includes(item.id))};
}

export function conversationTitle(text: string, template?: Pick<TaskTemplate, 'title' | 'prompt'>, autoTitle = true) {
  if (!autoTitle) return '新建对话';
  if (template && text.startsWith(template.prompt)) return template.title;
  return Array.from(text.split('\n')[0]).slice(0, 40).join('');
}

export function draftFromTask(draft: string, prompt: string) {
  const text = draft.trimEnd();
  if (text.split('\n\n').includes(prompt)) return draft;
  return text.trim() ? text + '\n\n' + prompt : prompt;
}

export type ScheduleMode = 'once' | 'daily' | 'weekdays' | 'custom';

export function scheduleFields(mode: ScheduleMode, time: string, custom: string, customOnce = false) {
  if (mode === 'custom') {
    const expression = custom.trim();
    if (!expression || expression.split(/\s+/).length !== 5) throw new Error('请输入五字段 Cron 表达式。');
    return {expression, one_shot: customOnce};
  }
  const match = /^([01][0-9]|2[0-3]):([0-5][0-9])$/.exec(time);
  if (!match) throw new Error('请选择有效的本地时间。');
  return {expression: Number(match[2]) + ' ' + Number(match[1]) + ' * * ' + (mode === 'weekdays' ? '1-5' : '*'),
    one_shot: mode === 'once'};
}

import {useLayoutEffect, useRef, useState} from 'react';

export function followingTail(following: boolean, previous: number, next: number, distance: number) {
  if (distance <= 1) return following || next > previous;
  if (next < previous - 1) return false;
  return following || (next > previous && distance <= 12);
}

export function tailStep(top: number, target: number, reduced: boolean) {
  return reduced || target - top < 2 ? target : top + Math.max(1, (target - top) * .25);
}

export function useConversationScroll(task: number | null, project: string, ready: boolean, settings: boolean, empty: boolean) {
  const conversation = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const lastTop = useRef(0);
  const frame = useRef(0);
  const [detached, setDetached] = useState(false);

  function setFollowing(next: boolean) {
    if (follow.current === next) return;
    follow.current = next;
    setDetached(!next);
  }

  function schedule() {
    if (!follow.current || frame.current || settings) return;
    const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const started = performance.now();
    function step(now: number) {
      frame.current = 0;
      const node = conversation.current;
      if (!node || !follow.current) return;
      const bottom = node.scrollHeight - node.clientHeight;
      if (node.scrollTop >= bottom - 1) return;
      node.scrollTop = tailStep(node.scrollTop, bottom, reduced || now - started >= 180);
      lastTop.current = node.scrollTop;
      if (node.scrollTop < bottom - 1) frame.current = requestAnimationFrame(step);
    }
    frame.current = requestAnimationFrame(step);
  }

  function returnToTail() {
    setFollowing(true);
    schedule();
  }

  function restore(position: number, sticking: boolean) {
    if (conversation.current) {
      const node = conversation.current;
      node.scrollTop = sticking ? node.scrollHeight : position;
      lastTop.current = node.scrollTop;
    }
    setFollowing(sticking);
  }

  function scroll() {
    const node = conversation.current;
    if (!node || settings) return;
    const distance = node.scrollHeight - node.scrollTop - node.clientHeight;
    setFollowing(followingTail(follow.current, lastTop.current, node.scrollTop, distance));
    lastTop.current = node.scrollTop;
    schedule();
  }

  function pause() {
    if ((conversation.current?.scrollTop ?? 0) > 0) setFollowing(false);
  }

  useLayoutEffect(() => {
    const node = conversation.current;
    if (node) {
      node.scrollTop = node.scrollHeight;
      lastTop.current = node.scrollTop;
    }
    setFollowing(true);
  }, [task, project, ready]);

  useLayoutEffect(() => {
    if (settings || !conversation.current) return;
    const observer = new ResizeObserver(schedule);
    observer.observe(conversation.current);
    if (content.current) observer.observe(content.current);
    return () => {
      observer.disconnect();
      if (frame.current) cancelAnimationFrame(frame.current);
      frame.current = 0;
    };
  }, [ready, settings, empty]);

  return {conversation, content, follow, detached, scroll, pause, restore, returnToTail};
}

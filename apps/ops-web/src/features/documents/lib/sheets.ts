function breakUnits(element: HTMLElement): HTMLElement[] {
  const style = getComputedStyle(element);
  const stacks =
    !element.isContentEditable &&
    style.breakAfter !== "avoid" &&
    (["block", "flow-root"].includes(style.display) ||
      (style.display === "flex" && style.flexDirection === "column") ||
      (style.display === "grid" && !style.gridTemplateColumns.includes(" ")));
  const children = [...element.children].filter((child) => {
    const childStyle = getComputedStyle(child);
    return (
      !childStyle.display.startsWith("inline") &&
      !["absolute", "fixed"].includes(childStyle.position)
    );
  }) as HTMLElement[];
  return stacks && children.length ? children.flatMap(breakUnits) : [element];
}

export function layOutSheets(
  page: HTMLElement,
  size: { height: number; margin: number; gap: number },
  pushed: Map<HTMLElement, string>,
): number {
  for (const [element, marginTop] of pushed)
    element.style.marginTop = marginTop;
  pushed.clear();

  const pitch = size.height + size.gap;
  const room = size.height - 2 * size.margin;
  const box = page.getBoundingClientRect();
  const scale = box.height / page.offsetHeight || 1;
  const span = (element: HTMLElement) => {
    const rect = element.getBoundingClientRect();
    return {
      top: (rect.top - box.top) / scale,
      bottom: (rect.bottom - box.top) / scale,
    };
  };
  const sheetOf = (top: number) => Math.floor(top / pitch);
  const items = [
    ...page.querySelectorAll<HTMLElement>('.dr-region[data-flows="true"]'),
  ].flatMap(breakUnits);

  for (let index = 0; index < items.length; index++) {
    const { top, bottom } = span(items[index]);
    const sheet = sheetOf(top);
    if (
      bottom <= sheet * pitch + size.height - size.margin + 0.5 ||
      bottom - top > room
    )
      continue;
    let first = index;
    while (
      first > 0 &&
      getComputedStyle(items[first - 1]).breakAfter === "avoid" &&
      sheetOf(span(items[first - 1]).top) === sheet &&
      bottom - span(items[first - 1]).top <= room
    )
      first--;
    const element = items[first];
    if (pushed.has(element)) continue;
    const target = (sheet + 1) * pitch + size.margin;
    pushed.set(element, element.style.marginTop);
    element.style.marginTop = `${parseFloat(getComputedStyle(element).marginTop) + target - span(element).top}px`;
    element.style.marginTop = `${parseFloat(element.style.marginTop) + target - span(element).top}px`;
    index = first;
  }

  const end = Math.max(
    0,
    ...[...page.querySelectorAll<HTMLElement>(".dr-region")].map(
      (region) => span(region).bottom,
    ),
  );
  return sheetOf(Math.max(0, end - size.margin)) + 1;
}

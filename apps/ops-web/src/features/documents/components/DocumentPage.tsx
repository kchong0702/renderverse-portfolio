import {
  DocumentView,
  EditingContext,
  PAGE_MM,
  pageCss,
  templates,
  type Editing,
  type RichValue,
} from "@renderverse/document-renderer";
import "@renderverse/document-renderer/fonts.css";
import "@renderverse/document-renderer/styles.css";
import { useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import type { DocumentRecord, Edit } from "../api/documents";
import { arrangementOf } from "../lib/arrangement";
import { layOutSheets } from "../lib/sheets";
import { useEditorStore } from "../state/editorStore";
import AddSkill from "./ui/AddSkill";
import BlockFrame from "./ui/BlockFrame";
import BulletItem from "./ui/BulletItem";
import EntryFrame from "./ui/EntryFrame";
import FormatToolbar from "./ui/FormatToolbar";
import { PageContext } from "./ui/PageContext";
import PlainField from "./ui/PlainField";
import RegionFrame from "./ui/RegionFrame";
import RichTextField from "./RichTextField";

const PX_PER_MM = 96 / 25.4;
const GAP_MM = 8;

const RichField = (props: { path: string; value: RichValue }) => (
  <RichTextField {...props} className="dr-rich" />
);

const toolbarAt = (frame: HTMLElement) => {
  const selection = window.getSelection();
  const rich = selection?.anchorNode?.parentElement?.closest("[data-rich]");
  if (!selection || selection.isCollapsed || !rich) return null;
  const rect = selection.getRangeAt(0).getBoundingClientRect();
  const box = frame.getBoundingClientRect();
  return {
    left: rect.left + rect.width / 2 - box.left,
    top: rect.top - box.top - 46,
  };
};

const editing: Editing = {
  Region: RegionFrame,
  BlockRoot: BlockFrame,
  Entry: EntryFrame,
  Bullet: BulletItem,
  Text: PlainField,
  RichText: RichField,
  AddSkill,
};

export default function DocumentPage({
  record,
  source,
  pending,
  pages,
  onPages,
  onEdit,
}: {
  record: DocumentRecord;
  source: string;
  pending: string[];
  onEdit: (edits: Edit[]) => void;
  pages: number;
  onPages: (pages: number) => void;
}) {
  const setToolbar = useEditorStore((state) => state.setToolbar);
  const well = useRef<HTMLDivElement>(null);
  const sheet = useRef<HTMLDivElement>(null);
  const pushed = useRef(new Map<HTMLElement, string>());
  const [available, setAvailable] = useState(0);
  const design = record.body.design;
  const template = templates[design.template] ?? templates.classic;
  const [width, height] = PAGE_MM[design.page_size];
  const zoom = Math.min(available / (width * PX_PER_MM), 1);

  useLayoutEffect(() => {
    const container = well.current;
    const page = sheet.current;
    const content = page?.querySelector<HTMLElement>(".dr-page");
    if (!container || !page || !content) return;
    const layOut = () => {
      setAvailable(container.clientWidth - 88);
      onPages(
        layOutSheets(
          page,
          {
            height: height * PX_PER_MM,
            margin: design.margins_mm * PX_PER_MM,
            gap: GAP_MM * PX_PER_MM,
          },
          pushed.current,
        ),
      );
    };
    layOut();
    const observer = new ResizeObserver(layOut);
    observer.observe(container);
    observer.observe(content);
    return () => observer.disconnect();
  });

  return (
    <div
      ref={well}
      className="bg-well flex justify-center rounded-[14px] px-11 py-10"
    >
      <div
        className="relative text-[#1C1917]"
        style={{ width: width * PX_PER_MM * zoom }}
        onMouseUp={(event) => setToolbar(toolbarAt(event.currentTarget))}
        onKeyUp={(event) => setToolbar(toolbarAt(event.currentTarget))}
      >
        <style>{pageCss(record.body, template)}</style>
        {Array.from({ length: pages }, (_, index) => (
          <div
            key={index}
            aria-hidden="true"
            className="pointer-events-none absolute right-0 left-0 bg-white shadow-[0_4px_18px_rgba(28,25,23,0.10)]"
            style={{
              top: index * (height + GAP_MM) * PX_PER_MM * zoom,
              height: height * PX_PER_MM * zoom,
            }}
          />
        ))}
        <div
          ref={sheet}
          className="pagedjs_page relative"
          style={
            {
              zoom: zoom || 1,
              width: `${width}mm`,
              minHeight: `${pages * (height + GAP_MM) - GAP_MM}mm`,
              padding: `${design.margins_mm}mm 0`,
              boxSizing: "border-box",
              "--unzoom": 1 / (zoom || 1),
            } as CSSProperties
          }
        >
          <PageContext.Provider
            value={{
              record,
              template,
              arrangement: arrangementOf(record.body, template),
              source,
              pending,
              edit: onEdit,
            }}
          >
            <EditingContext.Provider value={editing}>
              <DocumentView
                document={record.body}
                template={template}
                assetUrl={(hash) => record.body.assets?.[hash]?.uri ?? ""}
              />
            </EditingContext.Provider>
          </PageContext.Provider>
        </div>
        {Array.from({ length: pages - 1 }, (_, index) => (
          <div
            key={index}
            aria-hidden="true"
            className="bg-well pointer-events-none absolute right-0 left-0 z-[2]"
            style={{
              top:
                ((index + 1) * (height + GAP_MM) - GAP_MM) * PX_PER_MM * zoom,
              height: GAP_MM * PX_PER_MM * zoom,
            }}
          />
        ))}
        <FormatToolbar />
      </div>
    </div>
  );
}

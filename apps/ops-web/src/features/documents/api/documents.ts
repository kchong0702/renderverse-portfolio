import type {
  AnyBlock,
  AnyDocument,
  Award,
  Bullet,
  Certification,
  Contact,
  ContactKind,
  CustomEntry,
  Date as DocumentDate,
  Degree,
  Design,
  Job,
  LanguageSkill,
  Link,
  Paragraph,
  Project,
  Publication,
  RichValue,
  Skill,
  Tag,
  Value,
} from "@renderverse/document-renderer";
import type { ImportRecord } from "@/features/imports";
import i18n from "@/i18n";
import { ApiError, http } from "@/shared/api/http";
import { sha256Hex, type UploadTarget } from "@/shared/api/upload";
import { config } from "@/shared/config";

export type DocumentKind = AnyDocument["kind"];

export type Item =
  | Contact
  | Job
  | Degree
  | Project
  | Skill
  | LanguageSkill
  | Certification
  | Award
  | Publication
  | CustomEntry
  | Bullet
  | Link
  | Tag
  | Paragraph;

export type Edit =
  | {
      kind: "update_field";
      path: string;
      value: Value | RichValue | DocumentDate | ContactKind | Value[] | null;
    }
  | { kind: "insert_block"; after: string | null; block: AnyBlock }
  | { kind: "insert_item"; parent: string; after: string | null; item: Item }
  | { kind: "move"; path: string; after: string | null }
  | { kind: "delete"; path: string }
  | { kind: "update_visibility"; block: string; hidden: boolean }
  | { kind: "update_design"; design: Design };

export interface DocumentSummary {
  id: string;
  kind: DocumentKind;
  title: string;
  master: boolean;
  pending_changesets: number;
  updated_at: string;
}

type StoredDocument = AnyDocument & { design: Required<Design> };

export interface DocumentRecord extends DocumentSummary {
  body: StoredDocument;
  lines: { id: string; text: string }[];
  pending_body: StoredDocument | null;
}

export interface Changeset {
  id: string;
  agent: string;
  edits: Edit[];
  reason: string;
  status: "pending" | "accepted" | "rejected";
}

export interface ChangesetRecord {
  id: string;
  changeset: Changeset;
  created_at: string;
}

interface Render {
  artifact: string;
}

export const PHOTO_TYPES = ["image/png", "image/jpeg", "image/webp"];

export const PHOTO_MAX_BYTES = 10 * 1024 * 1024;

const URL = `${config.opsApiUrl}/documents`;

export const fetchDocuments = (signal?: AbortSignal) =>
  http.get<DocumentSummary[]>(URL, signal);

export const fetchDocument = (id: string, signal?: AbortSignal) =>
  http.get<DocumentRecord>(`${URL}/${id}`, signal);

export const createDocument = (create: { title: string; body: AnyDocument }) =>
  http.post<DocumentRecord>(URL, create);

export const editDocument = ({ id, edits }: { id: string; edits: Edit[] }) =>
  http.post<DocumentRecord>(`${URL}/${id}/edits`, { edits });

export const deleteDocument = (id: string) => http.delete(`${URL}/${id}`);

export const setMaster = (id: string) =>
  http.put<DocumentRecord>(`${URL}/${id}/master`, {});

export async function uploadPhoto({ id, file }: { id: string; file: File }) {
  const upload = {
    sha256: await sha256Hex(file),
    media_type: file.type,
    size: file.size,
    filename: file.name,
  };
  const target = await http.post<UploadTarget>(`${URL}/photo/uploads`, upload);
  const put = await fetch(target.url, {
    method: "PUT",
    headers: target.headers,
    body: file,
  }).catch(() => {
    throw new ApiError(0, i18n.t("documents.photo.networkFailed"));
  });
  if (!put.ok)
    throw new ApiError(
      put.status,
      i18n.t("errors.requestFailed", { status: put.status }),
    );
  return http.put<DocumentRecord>(`${URL}/${id}/photo`, upload);
}

export const fetchRender = (id: string) =>
  http.get<Render>(`${URL}/${id}/render`);

export const fetchChangesets = (id: string, signal?: AbortSignal) =>
  http.get<ChangesetRecord[]>(`${URL}/${id}/changesets`, signal);

export const decideChangeset = ({
  id,
  changesetId,
  status,
}: {
  id: string;
  changesetId: string;
  status: "accepted" | "rejected";
}) =>
  http.put<ChangesetRecord>(`${URL}/${id}/changesets/${changesetId}`, {
    status,
  });

export const undoChangesetEdit = ({
  id,
  changesetId,
  index,
}: {
  id: string;
  changesetId: string;
  index: number;
}) => http.delete(`${URL}/${id}/changesets/${changesetId}/edits/${index}`);

export const fetchImports = (signal?: AbortSignal) =>
  http.get<ImportRecord[]>(`${URL}/imports`, signal);

export const startImport = (file: File) => {
  const form = new FormData();
  form.append("file", file);
  return http.post<ImportRecord>(`${URL}/imports`, form);
};

export const cancelImport = (id: string) => http.delete(`${URL}/imports/${id}`);

import { formatApiErrorMessage } from "@/api/client";
import {
  deleteSyllabusTopicMutation,
  getSyllabusTreeOptions,
  reorderSyllabusTopicsMutation,
} from "@/api/generated/@tanstack/react-query.gen";
import type { SyllabusTopicNode } from "@/api/generated/types.gen";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { SyllabusImportDialog } from "@/features/syllabus/SyllabusImportDialog";
import { SyllabusTopicDialog } from "@/features/syllabus/SyllabusTopicDialog";
import {
  buildSiblingSwapPayload,
  flattenSyllabusTree,
} from "@/features/syllabus/syllabusTreeUtils";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowDown,
  ArrowUp,
  ChevronDown,
  ChevronRight,
  FileUp,
  ListTree,
  Pencil,
  Plus,
  Trash2,
} from "lucide-react";
import { type JSX, useMemo, useState } from "react";
import { Link, useParams } from "react-router";

interface TreeNodeRowProps {
  node: SyllabusTopicNode;
  siblings: readonly SyllabusTopicNode[];
  index: number;
  collapsedIds: ReadonlySet<string>;
  isMutating: boolean;
  onToggleCollapse: (id: string) => void;
  onAddChild: (parentId: string) => void;
  onEdit: (node: SyllabusTopicNode) => void;
  onDelete: (node: SyllabusTopicNode) => void;
  onMove: (siblings: readonly SyllabusTopicNode[], index: number, direction: "up" | "down") => void;
}

function SyllabusTreeNodeRow({
  node,
  siblings,
  index,
  collapsedIds,
  isMutating,
  onToggleCollapse,
  onAddChild,
  onEdit,
  onDelete,
  onMove,
}: TreeNodeRowProps): JSX.Element {
  const children = node.children ?? [];
  const hasChildren = children.length > 0;
  const isCollapsed = collapsedIds.has(node.id);
  const label = node.code ? `${node.code} ${node.title}` : node.title;

  return (
    <li className="space-y-1.5">
      <div
        className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 shadow-2xs transition-colors hover:border-slate-300"
        style={{ marginLeft: `${node.depth * 20}px` }}
      >
        <div className="flex min-w-0 flex-1 items-start gap-2">
          {hasChildren ? (
            <button
              type="button"
              aria-label={isCollapsed ? `Expandir ${label}` : `Recolher ${label}`}
              onClick={() => onToggleCollapse(node.id)}
              className="mt-0.5 rounded p-0.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900 cursor-pointer"
            >
              {isCollapsed ? (
                <ChevronRight className="h-4 w-4" />
              ) : (
                <ChevronDown className="h-4 w-4" />
              )}
            </button>
          ) : (
            <span className="mt-0.5 inline-block h-5 w-5 shrink-0" />
          )}

          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              {node.code && (
                <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-xs font-semibold text-slate-700">
                  {node.code}
                </span>
              )}
              <span className="text-sm font-medium text-slate-900">{node.title}</span>
              <Badge variant={node.total_chunk_count > 0 ? "success" : "warning"}>
                {node.total_chunk_count > 0
                  ? `${node.total_chunk_count} chunk${node.total_chunk_count === 1 ? "" : "s"}`
                  : "Sem bibliografia"}
              </Badge>
              {node.past_question_count > 0 && (
                <Badge variant="outline">{node.past_question_count} questões</Badge>
              )}
            </div>
            {node.description && (
              <p className="mt-0.5 text-xs text-slate-500">{node.description}</p>
            )}
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={`Mover ${label} para cima`}
            disabled={isMutating || index === 0}
            onClick={() => onMove(siblings, index, "up")}
          >
            <ArrowUp className="h-3.5 w-3.5" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={`Mover ${label} para baixo`}
            disabled={isMutating || index === siblings.length - 1}
            onClick={() => onMove(siblings, index, "down")}
          >
            <ArrowDown className="h-3.5 w-3.5" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={`Adicionar subtópico em ${label}`}
            disabled={isMutating || node.depth >= 6}
            onClick={() => onAddChild(node.id)}
          >
            <Plus className="h-3.5 w-3.5" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={`Editar ${label}`}
            disabled={isMutating}
            onClick={() => onEdit(node)}
          >
            <Pencil className="h-3.5 w-3.5" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={`Excluir ${label}`}
            className="text-red-600 hover:bg-red-50 hover:text-red-700"
            disabled={isMutating}
            onClick={() => onDelete(node)}
          >
            <Trash2 className="h-3.5 w-3.5" />
          </Button>
        </div>
      </div>

      {hasChildren && !isCollapsed && (
        <ul className="space-y-1.5">
          {children.map((child, childIdx) => (
            <SyllabusTreeNodeRow
              key={child.id}
              node={child}
              siblings={children}
              index={childIdx}
              collapsedIds={collapsedIds}
              isMutating={isMutating}
              onToggleCollapse={onToggleCollapse}
              onAddChild={onAddChild}
              onEdit={onEdit}
              onDelete={onDelete}
              onMove={onMove}
            />
          ))}
        </ul>
      )}
    </li>
  );
}

/**
 * Syllabus tree editor route (``/exams/:examId/syllabus``) combining asynchronous syllabus
 * document import (with ``page_range``) and interactive hierarchical topic CRUD + reordering.
 *
 * @returns {JSX.Element} Syllabus management screen.
 */
export function SyllabusPage(): JSX.Element {
  const { examId = "" } = useParams<{ examId: string }>();
  const queryClient = useQueryClient();

  const [collapsedIds, setCollapsedIds] = useState<Set<string>>(() => new Set());
  const [importOpen, setImportOpen] = useState(false);
  const [topicDialogOpen, setTopicDialogOpen] = useState(false);
  const [editingTopic, setEditingTopic] = useState<SyllabusTopicNode | null>(null);
  const [defaultParentId, setDefaultParentId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const treeQuery = useQuery({
    ...getSyllabusTreeOptions({ path: { exam_id: examId } }),
    enabled: Boolean(examId),
  });

  const tree = treeQuery.data ?? [];
  const flatTopics = useMemo(() => flattenSyllabusTree(tree), [tree]);
  const coveredCount = useMemo(
    () => flatTopics.filter((item) => item.total_chunk_count > 0).length,
    [flatTopics],
  );

  const invalidateSyllabus = async () => {
    await queryClient.invalidateQueries({
      predicate: (query) => {
        const first = query.queryKey[0];
        return (
          typeof first === "object" &&
          first !== null &&
          "_id" in first &&
          ((first as { _id?: unknown })._id === "getSyllabusTree" ||
            (first as { _id?: unknown })._id === "getExam" ||
            (first as { _id?: unknown })._id === "listExams")
        );
      },
    });
  };

  const reorderMutation = useMutation({
    ...reorderSyllabusTopicsMutation(),
    onSuccess: async () => {
      setActionError(null);
      await invalidateSyllabus();
    },
    onError: (error) => {
      setActionError(formatApiErrorMessage(error));
    },
  });

  const deleteMutation = useMutation({
    ...deleteSyllabusTopicMutation(),
    onSuccess: async () => {
      setActionError(null);
      await invalidateSyllabus();
    },
    onError: (error) => {
      setActionError(formatApiErrorMessage(error));
    },
  });

  const handleToggleCollapse = (id: string) => {
    setCollapsedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const handleMove = (
    siblings: readonly SyllabusTopicNode[],
    index: number,
    direction: "up" | "down",
  ) => {
    const items = buildSiblingSwapPayload(siblings, index, direction);
    if (!items) {
      return;
    }
    reorderMutation.mutate({
      path: { exam_id: examId },
      body: { items },
    });
  };

  const handleDelete = (node: SyllabusTopicNode) => {
    deleteMutation.mutate({
      path: { exam_id: examId, topic_id: node.id },
    });
  };

  const isMutating = reorderMutation.isPending || deleteMutation.isPending;

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">Árvore da Ementa</h1>
          <p className="mt-1 text-sm text-slate-600">
            Importe o conteúdo programático do edital ou edite manualmente disciplinas, subtópicos e
            a cobertura bibliográfica de cada nó.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          <Button type="button" variant="outline" onClick={() => setImportOpen(true)}>
            <FileUp className="h-4 w-4" />
            Importar edital
          </Button>
          <Button
            type="button"
            onClick={() => {
              setEditingTopic(null);
              setDefaultParentId(null);
              setTopicDialogOpen(true);
            }}
          >
            <Plus className="h-4 w-4" />
            Novo tópico raiz
          </Button>
        </div>
      </div>

      {flatTopics.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs text-slate-600">
          <div className="flex flex-wrap items-center gap-3">
            <span>
              <strong className="text-slate-900">{flatTopics.length}</strong> tópico(s) na ementa
            </span>
            <span>·</span>
            <span>
              <strong className="text-emerald-700">{coveredCount}</strong> com bibliografia ativa
            </span>
            <span>·</span>
            <span>
              <strong className="text-amber-700">{flatTopics.length - coveredCount}</strong>{" "}
              descoberto(s)
            </span>
          </div>
          {flatTopics.length - coveredCount > 0 && (
            <Link
              to={`/exams/${examId}/documents`}
              className="font-medium text-slate-900 underline underline-offset-2"
            >
              Enviar bibliografia para cobrir lacunas
            </Link>
          )}
        </div>
      )}

      {actionError && (
        <div
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
        >
          {actionError}
        </div>
      )}

      {treeQuery.isLoading && (
        <div className="space-y-2">
          {[1, 2, 3].map((idx) => (
            <div
              key={idx}
              className="h-14 animate-pulse rounded-xl border border-slate-200 bg-white"
            />
          ))}
        </div>
      )}

      {treeQuery.isError && (
        <Card className="border-red-200 bg-red-50/60">
          <CardContent className="p-5 text-sm text-red-800" role="alert">
            {formatApiErrorMessage(treeQuery.error)}
          </CardContent>
        </Card>
      )}

      {!treeQuery.isLoading && !treeQuery.isError && tree.length === 0 && (
        <Card className="border-dashed border-slate-300">
          <CardContent className="flex flex-col items-center justify-center py-14 text-center">
            <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-slate-100 text-slate-700">
              <ListTree className="h-6 w-6" />
            </div>
            <h2 className="mt-4 text-base font-semibold text-slate-900">
              Nenhum tópico cadastrado na ementa
            </h2>
            <p className="mt-1 max-w-md text-sm text-slate-600">
              Importe o PDF do edital para extração automática da árvore ou adicione manualmente as
              disciplinas e subtópicos.
            </p>
            <div className="mt-5 flex flex-wrap justify-center gap-2.5">
              <Button type="button" variant="outline" onClick={() => setImportOpen(true)}>
                <FileUp className="h-4 w-4" />
                Importar edital
              </Button>
              <Button
                type="button"
                onClick={() => {
                  setEditingTopic(null);
                  setDefaultParentId(null);
                  setTopicDialogOpen(true);
                }}
              >
                <Plus className="h-4 w-4" />
                Criar tópico manual
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {!treeQuery.isLoading && !treeQuery.isError && tree.length > 0 && (
        <ul aria-label="Árvore hierárquica da ementa" className="space-y-2">
          {tree.map((rootNode, idx) => (
            <SyllabusTreeNodeRow
              key={rootNode.id}
              node={rootNode}
              siblings={tree}
              index={idx}
              collapsedIds={collapsedIds}
              isMutating={isMutating}
              onToggleCollapse={handleToggleCollapse}
              onAddChild={(parentId) => {
                setEditingTopic(null);
                setDefaultParentId(parentId);
                setTopicDialogOpen(true);
              }}
              onEdit={(node) => {
                setEditingTopic(node);
                setDefaultParentId(node.parent_id);
                setTopicDialogOpen(true);
              }}
              onDelete={handleDelete}
              onMove={handleMove}
            />
          ))}
        </ul>
      )}

      <SyllabusImportDialog
        open={importOpen}
        examId={examId}
        onClose={() => setImportOpen(false)}
      />

      <SyllabusTopicDialog
        open={topicDialogOpen}
        examId={examId}
        topic={editingTopic}
        defaultParentId={defaultParentId}
        flatTopics={flatTopics}
        onClose={() => {
          setTopicDialogOpen(false);
          setEditingTopic(null);
        }}
      />
    </div>
  );
}

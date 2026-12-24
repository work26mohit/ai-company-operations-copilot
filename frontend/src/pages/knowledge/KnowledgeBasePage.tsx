import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { FileText, RefreshCw, Search, Trash2, Upload } from 'lucide-react'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { useToast } from '../../context/ToastContext'
import { documentService } from '../../services/documents/documentService'
import type {
  DocumentItem,
  DocumentProcessingStatus,
  RetrievalMode,
  RetrievalResultItem,
} from '../../types/document'
import { extractApiErrorInfo, extractApiErrorMessage } from '../../utils/errors'

const ALLOWED_EXTENSIONS = new Set(['pdf', 'docx', 'csv', 'txt'])
const MAX_CLIENT_BYTES = 10 * 1024 * 1024

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function statusBadgeVariant(
  status: DocumentProcessingStatus,
): 'emerald' | 'amber' | 'indigo' | 'rose' | 'slate' {
  if (status === 'completed') return 'emerald'
  if (status === 'failed') return 'rose'
  if (status === 'processing') return 'indigo'
  if (status === 'queued') return 'amber'
  return 'slate'
}

export function KnowledgeBasePage() {
  const [documents, setDocuments] = useState<DocumentItem[]>([])
  const [isLoadingDocs, setIsLoadingDocs] = useState(true)
  const [docsError, setDocsError] = useState<string | null>(null)

  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [isUploading, setIsUploading] = useState(false)
  const [busyDocId, setBusyDocId] = useState<string | null>(null)
  const [isReindexing, setIsReindexing] = useState(false)

  const [query, setQuery] = useState('')
  const [mode, setMode] = useState<RetrievalMode>('hybrid')
  const [topK, setTopK] = useState(5)
  const [isSearching, setIsSearching] = useState(false)
  const [searchError, setSearchError] = useState<string | null>(null)
  const [searchResults, setSearchResults] = useState<RetrievalResultItem[] | null>(null)

  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const { showToast } = useToast()

  const loadDocuments = useCallback(async (showSpinner = false) => {
    if (showSpinner) setIsLoadingDocs(true)
    try {
      const data = await documentService.listDocuments()
      setDocuments(data.items)
      setDocsError(null)
    } catch (err) {
      setDocsError(extractApiErrorMessage(err, 'Unable to load documents'))
    } finally {
      if (showSpinner) setIsLoadingDocs(false)
    }
  }, [])

  useEffect(() => {
    void loadDocuments(true)
  }, [loadDocuments])

  // Poll automatically while any document is queued or processing.
  useEffect(() => {
    const hasPending = documents.some((doc) =>
      ['uploaded', 'queued', 'processing'].includes(doc.processing_status),
    )
    if (!hasPending) return
    const timer = window.setInterval(() => {
      void loadDocuments(false)
    }, 3000)
    return () => window.clearInterval(timer)
  }, [documents, loadDocuments])

  const handleFileSelection = (file: File | null) => {
    setUploadError(null)
    if (!file) {
      setSelectedFile(null)
      return
    }
    const ext = file.name.split('.').pop()?.toLowerCase() ?? ''
    if (!ALLOWED_EXTENSIONS.has(ext)) {
      setSelectedFile(null)
      setUploadError('Unsupported file type. Allowed formats: PDF, DOCX, CSV, TXT.')
      return
    }
    if (file.size === 0) {
      setSelectedFile(null)
      setUploadError('Empty files cannot be uploaded.')
      return
    }
    if (file.size > MAX_CLIENT_BYTES) {
      setSelectedFile(null)
      setUploadError('File exceeds the 10 MB upload limit.')
      return
    }
    setSelectedFile(file)
  }

  const handleUpload = async (event: FormEvent) => {
    event.preventDefault()
    if (!selectedFile) {
      setUploadError('Select a PDF, DOCX, CSV, or TXT file first.')
      return
    }
    setUploadError(null)
    setIsUploading(true)
    try {
      const response = await documentService.uploadDocument(selectedFile)
      showToast(response.message, 'success')
      setSelectedFile(null)
      if (fileInputRef.current) fileInputRef.current.value = ''
      await loadDocuments(false)
    } catch (err) {
      const info = extractApiErrorInfo(err, 'Document upload failed')
      if (info.category === 'timeout') {
        void loadDocuments(false)
        const timeoutMsg =
          'Upload response timed out. Refreshing your document list to check whether the server already queued it.'
        setUploadError(timeoutMsg)
        showToast(timeoutMsg, 'error')
      } else {
        setUploadError(info.message)
        showToast(info.message, 'error')
      }
    } finally {
      setIsUploading(false)
    }
  }

  const handleReprocess = async (docId: string) => {
    setBusyDocId(docId)
    try {
      await documentService.reprocessDocument(docId)
      showToast('Document queued for reprocessing', 'info')
      await loadDocuments(false)
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Unable to reprocess document'), 'error')
    } finally {
      setBusyDocId(null)
    }
  }

  const handleDelete = async (docId: string, filename: string) => {
    setBusyDocId(docId)
    try {
      await documentService.deleteDocument(docId)
      showToast(`Deleted ${filename}`, 'info')
      await loadDocuments(false)
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Unable to delete document'), 'error')
    } finally {
      setBusyDocId(null)
    }
  }

  const handleReindexAll = async () => {
    setIsReindexing(true)
    try {
      await documentService.reindexLibrary()
      showToast('Library reindexing queued', 'success')
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Failed to queue library reindex'), 'error')
    } finally {
      setIsReindexing(false)
    }
  }

  const handleSearch = async (event: FormEvent) => {
    event.preventDefault()
    const trimmed = query.trim()
    if (!trimmed) {
      setSearchError('Enter a search query first.')
      return
    }
    setSearchError(null)
    setIsSearching(true)
    try {
      const data = await documentService.searchKnowledge({
        query: trimmed,
        mode,
        top_k: topK,
      })
      setSearchResults(data.results)
    } catch (err) {
      const message = extractApiErrorMessage(err, 'Search failed')
      setSearchError(message)
      showToast(message, 'error')
    } finally {
      setIsSearching(false)
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">Knowledge Base</h1>
          <p className="mt-1 text-sm text-slate-600">
            Upload private operational documents and test isolated FAISS + BM25 + RRF retrieval.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="secondary"
            isLoading={isReindexing}
            onClick={() => void handleReindexAll()}
          >
            <RefreshCw className="h-4 w-4" />
            Rebuild Indexes
          </Button>
        </div>
      </div>

      <Card
        title="Upload Knowledge Document"
        description="Supported formats: PDF, DOCX, CSV, TXT (max 10 MB). Documents are isolated strictly to your account."
      >
        <form onSubmit={(e) => void handleUpload(e)} className="space-y-4">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <input
              ref={fileInputRef}
              aria-label="Choose knowledge file"
              type="file"
              accept=".pdf,.docx,.csv,.txt"
              onChange={(e) => handleFileSelection(e.target.files?.[0] ?? null)}
              className="block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-700 file:mr-4 file:rounded-md file:border-0 file:bg-indigo-50 file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-indigo-700 hover:file:bg-indigo-100"
            />
            <Button type="submit" isLoading={isUploading} className="shrink-0">
              <Upload className="h-4 w-4" />
              {isUploading ? 'Uploading...' : 'Upload & Index'}
            </Button>
          </div>
          {selectedFile && (
            <p className="text-xs text-slate-600">
              Ready: <span className="font-medium text-slate-900">{selectedFile.name}</span> (
              {formatFileSize(selectedFile.size)})
            </p>
          )}
          {uploadError && (
            <p role="alert" className="text-sm font-medium text-rose-600">
              {uploadError}
            </p>
          )}
        </form>
      </Card>

      <Card
        title="Your Indexed Documents"
        description="Processing updates automatically while jobs are queued or running."
        action={
          <Button variant="ghost" onClick={() => void loadDocuments(true)}>
            <RefreshCw className="h-4 w-4" />
            Refresh
          </Button>
        }
      >
        {docsError ? (
          <p role="alert" className="text-sm text-rose-600">
            {docsError}
          </p>
        ) : isLoadingDocs ? (
          <p className="text-sm text-slate-500">Loading documents...</p>
        ) : documents.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-200 p-8 text-center">
            <FileText className="mx-auto h-8 w-8 text-slate-400" />
            <p className="mt-2 text-sm font-medium text-slate-700">No documents uploaded yet</p>
            <p className="mt-1 text-xs text-slate-500">
              Upload a PDF, DOCX, CSV, or TXT file above to start indexing.
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-slate-200 text-xs uppercase text-slate-500">
                <tr>
                  <th className="py-2 pr-4">Document</th>
                  <th className="py-2 pr-4">Type</th>
                  <th className="py-2 pr-4">Size</th>
                  <th className="py-2 pr-4">Chunks</th>
                  <th className="py-2 pr-4">Status</th>
                  <th className="py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {documents.map((doc) => (
                  <tr key={doc.id}>
                    <td className="py-3 pr-4">
                      <p className="font-medium text-slate-900">{doc.sanitized_filename}</p>
                      {doc.processing_error && (
                        <p className="mt-0.5 text-xs text-rose-600">{doc.processing_error}</p>
                      )}
                      {doc.embedding_model && (
                        <p className="mt-0.5 text-xs text-slate-500">
                          {doc.embedding_model} ({doc.embedding_dimension}d)
                        </p>
                      )}
                    </td>
                    <td className="py-3 pr-4 uppercase text-slate-600">{doc.file_type}</td>
                    <td className="py-3 pr-4 text-slate-600">{formatFileSize(doc.file_size)}</td>
                    <td className="py-3 pr-4 text-slate-700">{doc.chunk_count}</td>
                    <td className="py-3 pr-4">
                      <Badge variant={statusBadgeVariant(doc.processing_status)}>
                        {doc.processing_status}
                      </Badge>
                    </td>
                    <td className="py-3 text-right">
                      <div className="inline-flex items-center gap-2">
                        <Button
                          variant="secondary"
                          disabled={
                            busyDocId === doc.id ||
                            doc.processing_status === 'queued' ||
                            doc.processing_status === 'processing'
                          }
                          onClick={() => void handleReprocess(doc.id)}
                          aria-label={`Reprocess ${doc.sanitized_filename}`}
                        >
                          <RefreshCw className="h-3.5 w-3.5" />
                        </Button>
                        <Button
                          variant="danger"
                          disabled={busyDocId === doc.id}
                          onClick={() => void handleDelete(doc.id, doc.sanitized_filename)}
                          aria-label={`Delete ${doc.sanitized_filename}`}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card
        title="Hybrid Retrieval Explorer"
        description="Compare FAISS semantic search, BM25 keyword search, and Reciprocal Rank Fusion (RRF)."
      >
        <form onSubmit={(e) => void handleSearch(e)} className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-12">
            <div className="sm:col-span-6">
              <label htmlFor="retrieval-query" className="sr-only">
                Retrieval search query
              </label>
              <input
                id="retrieval-query"
                type="text"
                placeholder="Search policies, error codes, or procedures..."
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                className="block w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-200"
              />
            </div>
            <div className="sm:col-span-3">
              <label htmlFor="retrieval-mode" className="sr-only">
                Retrieval mode
              </label>
              <select
                id="retrieval-mode"
                value={mode}
                onChange={(e) => setMode(e.target.value as RetrievalMode)}
                className="block w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm text-slate-900 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-200"
              >
                <option value="hybrid">Hybrid (RRF)</option>
                <option value="vector">Semantic (FAISS)</option>
                <option value="keyword">Keyword (BM25)</option>
              </select>
            </div>
            <div className="sm:col-span-1">
              <label htmlFor="retrieval-topk" className="sr-only">
                Top K
              </label>
              <select
                id="retrieval-topk"
                value={topK}
                onChange={(e) => setTopK(Number(e.target.value))}
                className="block w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2.5 text-sm text-slate-900 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-200"
              >
                <option value={3}>Top 3</option>
                <option value={5}>Top 5</option>
                <option value={10}>Top 10</option>
              </select>
            </div>
            <div className="sm:col-span-2">
              <Button type="submit" isLoading={isSearching} className="w-full">
                <Search className="h-4 w-4" />
                Search
              </Button>
            </div>
          </div>

          {searchError && (
            <p role="alert" className="text-sm font-medium text-rose-600">
              {searchError}
            </p>
          )}
        </form>

        {searchResults !== null && (
          <div className="mt-6 space-y-3">
            {searchResults.length === 0 ? (
              <p className="text-sm text-slate-500">
                No matching chunks found in your indexed documents.
              </p>
            ) : (
              searchResults.map((item) => (
                <div
                  key={item.chunk_id}
                  className="rounded-lg border border-slate-200 bg-slate-50 p-4"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-semibold text-slate-900">{item.filename}</span>
                      {item.page_number !== null && (
                        <Badge variant="slate">Page {item.page_number}</Badge>
                      )}
                      {item.section_title && <Badge variant="slate">{item.section_title}</Badge>}
                    </div>
                    <div className="flex items-center gap-2">
                      <Badge variant="indigo">{item.retrieval_source}</Badge>
                      <span className="font-mono text-xs text-slate-600">
                        score: {item.score.toFixed(4)}
                      </span>
                    </div>
                  </div>
                  <p className="mt-2 whitespace-pre-wrap text-sm text-slate-700">
                    {item.relevant_text}
                  </p>
                </div>
              ))
            )}
          </div>
        )}
      </Card>
    </div>
  )
}

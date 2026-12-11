export type DocumentProcessingStatus =
  | 'uploaded'
  | 'queued'
  | 'processing'
  | 'completed'
  | 'failed'

export interface DocumentItem {
  id: string
  owner_user_id: string
  original_filename: string
  sanitized_filename: string
  file_type: 'pdf' | 'docx' | 'csv' | 'txt'
  mime_type: string
  file_size: number
  sha256_checksum: string
  processing_status: DocumentProcessingStatus
  processing_error: string | null
  chunk_count: number
  embedding_provider: string | null
  embedding_model: string | null
  embedding_dimension: number | null
  created_at: string
  updated_at: string
  processed_at: string | null
}

export interface DocumentListResponse {
  items: DocumentItem[]
  total: number
}

export interface DocumentUploadResponse {
  document: DocumentItem
  message: string
}

export type RetrievalMode = 'hybrid' | 'vector' | 'keyword'

export interface RetrievalSearchRequest {
  query: string
  mode: RetrievalMode
  top_k: number
  document_ids?: string[]
}

export interface RetrievalResultItem {
  chunk_id: string
  document_id: string
  filename: string
  relevant_text: string
  score: number
  retrieval_source: RetrievalMode
  chunk_index: number
  page_number: number | null
  section_title: string | null
  metadata: Record<string, unknown>
}

export interface RetrievalSearchResponse {
  query: string
  mode: RetrievalMode
  top_k: number
  results: RetrievalResultItem[]
}

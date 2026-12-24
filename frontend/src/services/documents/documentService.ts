import type {
  DocumentItem,
  DocumentListResponse,
  DocumentUploadResponse,
  RetrievalSearchRequest,
  RetrievalSearchResponse,
} from '../../types/document'
import { apiClient } from '../api/apiClient'

export const documentService = {
  async listDocuments(): Promise<DocumentListResponse> {
    const response = await apiClient.get<DocumentListResponse>('/documents')
    return response.data
  },

  async uploadDocument(file: File): Promise<DocumentUploadResponse> {
    const formData = new FormData()
    formData.append('file', file)
    const response = await apiClient.post<DocumentUploadResponse>('/documents/upload', formData, {
      timeout: 60000,
      headers: {
        'Content-Type': 'multipart/form-data',
      },
    })
    return response.data
  },

  async reprocessDocument(documentId: string): Promise<DocumentItem> {
    const response = await apiClient.post<DocumentItem>(`/documents/${documentId}/reprocess`)
    return response.data
  },

  async reindexLibrary(): Promise<void> {
    await apiClient.post('/documents/reindex')
  },

  async deleteDocument(documentId: string): Promise<void> {
    await apiClient.delete(`/documents/${documentId}`)
  },

  async searchKnowledge(payload: RetrievalSearchRequest): Promise<RetrievalSearchResponse> {
    const response = await apiClient.post<RetrievalSearchResponse>('/retrieval/search', payload)
    return response.data
  },
}

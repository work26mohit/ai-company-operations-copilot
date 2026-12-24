import { AxiosError, AxiosHeaders } from 'axios'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../app/App'
import { authService } from '../services/auth/authService'
import { documentService } from '../services/documents/documentService'
import type { DocumentItem } from '../types/document'
import type { User } from '../types/auth'

vi.mock('../services/auth/authService', () => ({
  authService: {
    register: vi.fn(),
    login: vi.fn(),
    restoreSession: vi.fn(),
    logout: vi.fn(),
    getMe: vi.fn(),
    listUsers: vi.fn(),
    getHealth: vi.fn(),
  },
}))

vi.mock('../services/documents/documentService', () => ({
  documentService: {
    listDocuments: vi.fn(),
    uploadDocument: vi.fn(),
    reprocessDocument: vi.fn(),
    reindexLibrary: vi.fn(),
    deleteDocument: vi.fn(),
    searchKnowledge: vi.fn(),
  },
}))

const mockedAuth = vi.mocked(authService)
const mockedDocs = vi.mocked(documentService)

const TEST_USER: User = {
  id: '11111111-1111-1111-1111-111111111111',
  email: 'alex@company.com',
  full_name: 'Alex Morgan',
  role: 'employee',
  is_active: true,
  created_at: '2026-12-10T00:00:00Z',
  updated_at: '2026-12-10T00:00:00Z',
}

const SAMPLE_DOC: DocumentItem = {
  id: '22222222-2222-2222-2222-222222222222',
  owner_user_id: TEST_USER.id,
  original_filename: 'ops_handbook.txt',
  sanitized_filename: 'ops_handbook.txt',
  file_type: 'txt',
  mime_type: 'text/plain',
  file_size: 2048,
  sha256_checksum: 'a'.repeat(64),
  processing_status: 'completed',
  processing_error: null,
  chunk_count: 3,
  embedding_provider: 'gemini',
  embedding_model: 'gemini-embedding-001',
  embedding_dimension: 768,
  created_at: '2026-12-10T00:00:00Z',
  updated_at: '2026-12-10T00:00:00Z',
  processed_at: '2026-12-10T00:01:00Z',
}

describe('Knowledge Base Page & Hybrid Retrieval UI', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedAuth.restoreSession.mockResolvedValue({
      access_token: 'valid-jwt',
      token_type: 'bearer',
      expires_in: 900,
      user: TEST_USER,
    })
  })

  it('renders empty state, validates file upload, uploads valid document, searches, and deletes', async () => {
    const user = userEvent.setup()
    mockedDocs.listDocuments
      .mockResolvedValueOnce({ items: [], total: 0 })
      .mockResolvedValueOnce({ items: [SAMPLE_DOC], total: 1 })
      .mockResolvedValueOnce({ items: [], total: 0 })

    mockedDocs.uploadDocument.mockResolvedValueOnce({
      document: { ...SAMPLE_DOC, processing_status: 'queued', chunk_count: 0 },
      message: 'Document uploaded and queued for processing',
    })
    mockedDocs.searchKnowledge.mockResolvedValueOnce({
      query: 'approval policy',
      mode: 'hybrid',
      top_k: 5,
      results: [
        {
          chunk_id: '33333333-3333-3333-3333-333333333333',
          document_id: SAMPLE_DOC.id,
          filename: 'ops_handbook.txt',
          relevant_text: 'Production changes require approval from an operator or admin.',
          score: 0.032787,
          retrieval_source: 'hybrid',
          chunk_index: 0,
          page_number: 1,
          section_title: null,
          metadata: {},
        },
      ],
    })
    mockedDocs.deleteDocument.mockResolvedValueOnce()

    render(
      <MemoryRouter initialEntries={['/knowledge']}>
        <App />
      </MemoryRouter>,
    )

    expect(await screen.findByText(/no documents uploaded yet/i)).toBeInTheDocument()

    // Reject empty file without calling backend
    const fileInput = screen.getByLabelText(/choose knowledge file/i) as HTMLInputElement
    const emptyFile = new File([], 'empty.txt', { type: 'text/plain' })
    await user.upload(fileInput, emptyFile)
    expect(await screen.findByText(/empty files cannot be uploaded/i)).toBeInTheDocument()
    expect(mockedDocs.uploadDocument).not.toHaveBeenCalled()

    // Upload valid file
    const validFile = new File(['Approval policy details'], 'ops_handbook.txt', {
      type: 'text/plain',
    })
    await user.upload(fileInput, validFile)
    await user.click(screen.getByRole('button', { name: /upload & index/i }))

    await waitFor(() => {
      expect(mockedDocs.uploadDocument).toHaveBeenCalledTimes(1)
    })
    expect(await screen.findByText('ops_handbook.txt')).toBeInTheDocument()

    // Execute hybrid search
    await user.type(screen.getByLabelText(/retrieval search query/i), 'approval policy')
    await user.click(screen.getByRole('button', { name: /^search$/i }))

    expect(
      await screen.findByText(/production changes require approval/i),
    ).toBeInTheDocument()
    expect(screen.getByText('hybrid')).toBeInTheDocument()

    // Delete document
    await user.click(screen.getByRole('button', { name: /delete ops_handbook\.txt/i }))
    await waitFor(() => {
      expect(mockedDocs.deleteDocument).toHaveBeenCalledWith(SAMPLE_DOC.id)
    })
  })

  it('disables reprocess while queued and refreshes documents after an upload timeout', async () => {
    const user = userEvent.setup()
    const queuedDoc: DocumentItem = {
      ...SAMPLE_DOC,
      processing_status: 'queued',
      chunk_count: 0,
      embedding_model: null,
      embedding_dimension: null,
      processed_at: null,
    }
    mockedDocs.listDocuments
      .mockResolvedValueOnce({ items: [], total: 0 })
      .mockResolvedValueOnce({ items: [queuedDoc], total: 1 })

    const timeoutErr = new AxiosError(
      'timeout of 60000ms exceeded',
      'ECONNABORTED',
      { headers: new AxiosHeaders() },
    )
    mockedDocs.uploadDocument.mockRejectedValueOnce(timeoutErr)

    render(
      <MemoryRouter initialEntries={['/knowledge']}>
        <App />
      </MemoryRouter>,
    )

    expect(await screen.findByText(/no documents uploaded yet/i)).toBeInTheDocument()

    const fileInput = screen.getByLabelText(/choose knowledge file/i) as HTMLInputElement
    const validFile = new File(['Queued policy details'], 'ops_handbook.txt', {
      type: 'text/plain',
    })
    await user.upload(fileInput, validFile)
    await user.click(screen.getByRole('button', { name: /upload & index/i }))

    await waitFor(() => {
      expect(mockedDocs.listDocuments).toHaveBeenCalledTimes(2)
    })
    expect(
      (await screen.findAllByText(/upload response timed out\. refreshing your document list/i)).length,
    ).toBeGreaterThanOrEqual(1)

    const reprocessButton = await screen.findByRole('button', {
      name: /reprocess ops_handbook\.txt/i,
    })
    expect(reprocessButton).toBeDisabled()
  })
})

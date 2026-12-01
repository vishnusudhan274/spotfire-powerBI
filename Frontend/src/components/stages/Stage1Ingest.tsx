import React, { useRef, useState } from 'react';
import {
  UploadCloud,
  FileCode,
  Server,
  AlertTriangle,
  CheckCircle2,
  File,
} from 'lucide-react';

interface Stage1IngestProps {
  projectId: string | null;
  applicationId: string | null;
  onCompleteStage: (createdSnapshotId?: string) => void;
  onNextStage: (createdSnapshotId?: string) => void;
  onSnapshotCreated?: (snapshotId: string, fileName?: string) => void;
}

interface UploadResult {
  status?: string;
  stage?: string;
  projectId?: string;
  applicationId?: string;
  filename?: string;
  sizeBytes?: number;
  sha256?: string;
  snapshotId?: string;
  extractedCount?: number;
  message?: string;
  detail?: string | object;
}

const API_BASE_URL = '/api';

export const Stage1Ingest: React.FC<Stage1IngestProps> = ({
  projectId,
  applicationId,
  onCompleteStage,
  onNextStage,
  onSnapshotCreated,
}) => {
  const [activeTab, setActiveTab] = useState<'upload' | 'connector'>(
    'upload',
  );

  const [selectedFile, setSelectedFile] =
    useState<File | null>(null);

  const [isUploading, setIsUploading] =
    useState(false);

  const [uploadResult, setUploadResult] =
    useState<UploadResult | null>(null);

  const [uploadError, setUploadError] =
    useState('');

  /*
   * NEW: controls the "Upload a file" popup shown
   * when the user tries to continue without a file.
   */
  const [showNoFilePopup, setShowNoFilePopup] =
    useState(false);

  const fileInputRef =
    useRef<HTMLInputElement>(null);

  /*
   * Always trim IDs before using them.
   *
   * These MUST be the real backend IDs:
   *
   * projectId     -> e.g. proj-global-fin
   * applicationId -> e.g. app-fx-exposure
   *
   * Never use frontend display IDs such as:
   * GFCM-2026
   * fx-risk
   */
  const resolvedProjectId =
    projectId?.trim() || '';

  const resolvedApplicationId =
    applicationId?.trim() || '';

  const hasValidBackendContext =
    Boolean(
      resolvedProjectId &&
        resolvedApplicationId,
    );

  const handleFileSelect = (
    file: File | null,
  ) => {
    if (!file) {
      return;
    }

    setUploadError('');
    setUploadResult(null);

    if (
      !file.name
        .toLowerCase()
        .endsWith('.dxp')
    ) {
      setUploadError(
        'Please select a valid Spotfire .dxp file.',
      );

      setSelectedFile(null);
      return;
    }

    setSelectedFile(file);
  };

  const handleBrowseClick = () => {
    fileInputRef.current?.click();
  };

  const handleInputChange = (
    event: React.ChangeEvent<HTMLInputElement>,
  ) => {
    const file =
      event.target.files?.[0] ||
      null;

    handleFileSelect(file);

    /*
     * Allow selecting the same file again
     * after a failed attempt.
     */
    event.target.value = '';
  };

  const handleDrop = (
    event: React.DragEvent<HTMLDivElement>,
  ) => {
    event.preventDefault();

    const file =
      event.dataTransfer.files?.[0] ||
      null;

    handleFileSelect(file);
  };

  const handleDragOver = (
    event: React.DragEvent<HTMLDivElement>,
  ) => {
    event.preventDefault();
  };

  const getBackendErrorMessage = (
    data: UploadResult,
    responseStatus: number,
  ): string => {
    if (
      typeof data?.message ===
      'string' &&
      data.message.trim()
    ) {
      return data.message;
    }

    if (
      typeof data?.detail ===
      'string' &&
      data.detail.trim()
    ) {
      return data.detail;
    }

    if (
      data?.detail &&
      typeof data.detail ===
        'object'
    ) {
      try {
        return JSON.stringify(
          data.detail,
        );
      } catch {
        return `Upload failed with status ${responseStatus}.`;
      }
    }

    return `Upload failed with status ${responseStatus}.`;
  };

  const handleUpload = async () => {
    setUploadError('');

    /*
     * Validate file first.
     *
     * CHANGED: instead of only setting an inline error,
     * open the "Upload a file" popup.
     */
    if (!selectedFile) {
      setShowNoFilePopup(true);
      return;
    }

    /*
     * Validate the REAL backend project ID.
     */
    if (!resolvedProjectId) {
      setUploadError(
        'No project is selected. Please select a project before uploading.',
      );
      return;
    }

    /*
     * Validate the REAL backend application ID.
     *
     * The backend route is:
     *
     * /v1/projects/{project_id}/apps/{application_id}/uploads/direct
     *
     * Therefore applicationId cannot be null.
     */
    if (!resolvedApplicationId) {
      setUploadError(
        'No application is selected. Open the application from the Catalog before uploading.',
      );
      return;
    }

    setIsUploading(true);
    setUploadResult(null);

    try {
      const formData =
        new FormData();

      formData.append(
        'file',
        selectedFile,
      );

      /*
       * Build the endpoint using ONLY
       * the resolved backend IDs.
       */
      const uploadUrl =
        `${API_BASE_URL}/v1/projects/` +
        `${encodeURIComponent(
          resolvedProjectId,
        )}` +
        `/apps/` +
        `${encodeURIComponent(
          resolvedApplicationId,
        )}` +
        `/uploads/direct`;

      console.log(
        '[Stage1] Upload context:',
        {
          projectId:
            resolvedProjectId,
          applicationId:
            resolvedApplicationId,
          filename:
            selectedFile.name,
        },
      );

      console.log(
        '[Stage1] Upload URL:',
        uploadUrl,
      );

      const response =
        await fetch(
          uploadUrl,
          {
            method: 'POST',

            headers: {
              /*
               * Demo authorization headers.
               *
               * These are not being used as
               * credentials.
               */
              'x-user-role': 'admin',
              'x-user-name': 'Lakshna',
            },

            body: formData,
          },
        );

      /*
       * Read response safely.
       */
      let data: UploadResult;

      const contentType =
        response.headers.get(
          'content-type',
        ) || '';

      if (
        contentType.includes(
          'application/json',
        )
      ) {
        data =
          (await response.json()) as UploadResult;
      } else {
        const text =
          await response.text();

        data = {
          message: text,
        };
      }

      /*
       * Backend returned an error.
       */
      if (!response.ok) {
        throw new Error(
          getBackendErrorMessage(
            data,
            response.status,
          ),
        );
      }

      /*
       * Upload must return a snapshot ID.
       */
      if (
        !data.snapshotId ||
        !data.snapshotId.trim()
      ) {
        throw new Error(
          'Upload succeeded but the backend did not return a snapshotId.',
        );
      }

      /*
       * Verify backend project ID.
       */
      if (
        data.projectId &&
        data.projectId.trim() !==
          resolvedProjectId
      ) {
        throw new Error(
          `Backend returned projectId "${data.projectId}" but the selected project is "${resolvedProjectId}".`,
        );
      }

      /*
       * Verify backend application ID.
       */
      if (
        data.applicationId &&
        data.applicationId.trim() !==
          resolvedApplicationId
      ) {
        throw new Error(
          `Backend returned applicationId "${data.applicationId}" but the selected application is "${resolvedApplicationId}".`,
        );
      }

      /*
       * Save successful backend response.
       */
      setUploadResult(data);

      console.log(
        '[Stage1] DXP upload successful:',
        data,
      );

      /*
       * Snapshot is now authoritative for
       * Stage 2 and later stages.
       */
      await onSnapshotCreated?.(
        data.snapshotId,
        data.filename || selectedFile.name,
      );

      /*
       * Mark Stage 1 complete only after
       * backend confirms ingestion.
       */
      await onCompleteStage(data.snapshotId);

      /*
       * Give the user a short moment to see
       * the success message before moving to
       * Stage 2.
       */
      window.setTimeout(() => {
        onNextStage(data.snapshotId);
      }, 700);
    } catch (error: unknown) {
      console.error(
        '[Stage1] DXP upload failed:',
        error,
      );

      const message =
        error instanceof Error
          ? error.message
          : 'Unable to upload the DXP file. Make sure the backend is running on port 8000.';

      setUploadError(message);
    } finally {
      setIsUploading(false);
    }
  };

  return (
    <div className="space-y-6">

      {/* NEW: No-file popup */}
      {showNoFilePopup && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40"
          role="dialog"
          aria-modal="true"
          onClick={() => setShowNoFilePopup(false)}
        >
          <div
            className="bg-white rounded-lg border border-[#E3E8EF] shadow-xl p-6 max-w-sm w-full mx-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start gap-3">
              <AlertTriangle className="w-5 h-5 text-amber-600 shrink-0 mt-0.5" />
              <div>
                <h4 className="text-sm font-bold text-slate-900">
                  Upload a file
                </h4>
                <p className="text-xs text-slate-600 mt-1">
                  Please upload a Spotfire .dxp file before continuing.
                </p>
              </div>
            </div>

            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowNoFilePopup(false)}
                className="px-4 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded"
              >
                Close
              </button>
              <button
                type="button"
                onClick={() => {
                  setShowNoFilePopup(false);
                  handleBrowseClick();
                }}
                className="px-4 py-1.5 text-xs font-bold text-white bg-[#0B1B33] hover:bg-[#162A4D] rounded"
              >
                Browse Files
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Success message */}
      {uploadResult && (
        <div className="bg-green-50 border border-green-200 rounded-lg p-4 flex items-start gap-3">

          <CheckCircle2 className="w-5 h-5 text-green-600 shrink-0 mt-0.5" />

          <div>

            <div className="text-xs font-bold text-green-900">
              DXP uploaded and extracted successfully
            </div>

            <div className="text-xs text-green-800 mt-1">
              {uploadResult.filename ||
                selectedFile?.name ||
                'DXP file'}
              {' • '}
              {uploadResult.extractedCount ??
                0}
              {' objects extracted'}
            </div>

            {uploadResult.snapshotId && (
              <div className="text-[10px] font-mono text-green-700 mt-1">
                Snapshot:{' '}
                {uploadResult.snapshotId}
              </div>
            )}

          </div>

        </div>
      )}

      {/* Error */}
      {uploadError && (
        <div className="bg-red-50 border border-red-200 rounded-lg p-4 flex items-start gap-3">

          <AlertTriangle className="w-5 h-5 text-red-600 shrink-0 mt-0.5" />

          <div>

            <div className="text-xs font-bold text-red-900">
              Upload failed
            </div>

            <div className="text-xs text-red-800 mt-1">
              {uploadError}
            </div>

          </div>

        </div>
      )}

      {/* Main container */}
      <div className="bg-white rounded-lg border border-[#E3E8EF] shadow-xs p-6 space-y-6">

        {/* Tabs */}
        <div className="flex items-center gap-6 border-b border-[#E3E8EF] -mx-6 px-6 -mt-2 pb-3">

          <button
            type="button"
            onClick={() =>
              setActiveTab('upload')
            }
            className={`flex items-center gap-2 text-xs font-bold pb-1 cursor-pointer transition-colors relative ${
              activeTab === 'upload'
                ? 'text-[#0B1B33]'
                : 'text-slate-500 hover:text-slate-800'
            }`}
          >
            <UploadCloud className="w-4 h-4 text-[#0B6EBD]" />

            <span>
              Direct DXP Package Upload
            </span>

            {activeTab === 'upload' && (
              <span className="absolute -bottom-3 left-0 right-0 h-0.5 bg-[#0B6EBD]" />
            )}
          </button>

          <button
            type="button"
            onClick={() =>
              setActiveTab('connector')
            }
            className={`flex items-center gap-2 text-xs font-bold pb-1 cursor-pointer transition-colors relative ${
              activeTab === 'connector'
                ? 'text-[#0B1B33]'
                : 'text-slate-500 hover:text-slate-800'
            }`}
          >
            <Server className="w-4 h-4 text-slate-500" />

            <span>
              Spotfire Server Library Connector
            </span>

            {activeTab === 'connector' && (
              <span className="absolute -bottom-3 left-0 right-0 h-0.5 bg-[#0B6EBD]" />
            )}
          </button>

        </div>

        {activeTab === 'upload' ? (
          <>

            {/* Hidden real file input */}
            <input
              ref={fileInputRef}
              type="file"
              accept=".dxp,application/octet-stream"
              className="hidden"
              onChange={
                handleInputChange
              }
            />

            {/* Upload zone */}
            <div
              onDrop={handleDrop}
              onDragOver={
                handleDragOver
              }
              className="border-2 border-dashed border-slate-300 hover:border-[#0B6EBD] rounded-lg p-12 text-center bg-slate-50/40 hover:bg-blue-50/20 transition-all flex flex-col items-center justify-center"
            >

              <div className="w-12 h-12 rounded-full bg-[#0B6EBD] text-white flex items-center justify-center mb-4 shadow-xs">
                <UploadCloud className="w-6 h-6" />
              </div>

              <h3 className="text-sm font-bold text-slate-900">
                Drag and drop your Spotfire .dxp file here
              </h3>

              <p className="text-xs text-slate-500 mt-1">
                Supports Spotfire .dxp packages.
              </p>

              <button
                type="button"
                onClick={
                  handleBrowseClick
                }
                className="mt-4 px-4 py-1.5 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded shadow-xs transition-colors"
              >
                Browse Local Files
              </button>

            </div>

            {/* Selected file */}
            {selectedFile && (
              <div className="bg-blue-50 border border-blue-200 rounded-lg p-4 flex items-center justify-between">

                <div className="flex items-center gap-3 min-w-0">

                  <div className="w-8 h-8 rounded bg-blue-100 text-[#0B6EBD] flex items-center justify-center shrink-0">
                    <FileCode className="w-4 h-4" />
                  </div>

                  <div className="min-w-0">

                    <div className="text-xs font-bold text-slate-900 truncate">
                      {selectedFile.name}
                    </div>

                    <div className="text-[11px] text-slate-500 mt-0.5">
                      {(
                        selectedFile.size /
                        (1024 * 1024)
                      ).toFixed(2)}
                      {' MB • Ready to upload'}
                    </div>

                  </div>

                </div>

                <button
                  type="button"
                  onClick={
                    handleUpload
                  }
                  disabled={
                    isUploading ||
                    !hasValidBackendContext
                  }
                  className="px-5 py-2 text-xs font-bold text-white bg-[#0B1B33] hover:bg-[#162A4D] disabled:opacity-60 disabled:cursor-not-allowed rounded shadow-xs transition-colors flex items-center gap-2 shrink-0"
                >
                  <UploadCloud className="w-4 h-4" />

                  <span>
                    {isUploading
                      ? 'Uploading & Extracting...'
                      : 'Upload & Extract'}
                  </span>
                </button>

              </div>
            )}

            {/* Backend extraction result */}
            {uploadResult && (
              <div className="bg-slate-50 border border-slate-200 rounded-lg p-4">

                <div className="flex items-center gap-3">

                  <div className="w-8 h-8 rounded bg-green-100 text-green-600 flex items-center justify-center">
                    <CheckCircle2 className="w-4 h-4" />
                  </div>

                  <div>

                    <div className="text-xs font-bold text-slate-900">
                      Stage 1 extraction complete
                    </div>

                    <div className="text-[11px] text-slate-500 mt-0.5">
                      {uploadResult.extractedCount ??
                        0}
                      {' Spotfire objects are ready for Stage 2 inventory.'}
                    </div>

                  </div>

                </div>

              </div>
            )}

            {/* Missing backend application warning */}
            {!hasValidBackendContext && (
              <div className="bg-amber-50 border border-amber-200 rounded-lg p-4 flex items-start gap-3">

                <AlertTriangle className="w-5 h-5 text-amber-600 shrink-0 mt-0.5" />

                <div>

                  <div className="text-xs font-bold text-amber-900">
                    Application context required
                  </div>

                  <div className="text-[11px] text-amber-800 mt-1">
                    Stage 1 must be opened from a real backend application. The upload cannot start until both the project ID and application ID are available.
                  </div>

                  <div className="text-[10px] font-mono text-amber-700 mt-2">
                    projectId =
                    {' '}
                    {resolvedProjectId ||
                      'null'}
                    {' | '}
                    applicationId =
                    {' '}
                    {resolvedApplicationId ||
                      'null'}
                  </div>

                </div>

              </div>
            )}

            {/* No file selected */}
            {!selectedFile &&
              !uploadResult && (
                <div className="bg-slate-50 border border-slate-200 rounded-lg p-4 flex items-center gap-3">

                  <div className="w-8 h-8 rounded bg-slate-200 text-slate-500 flex items-center justify-center">
                    <File className="w-4 h-4" />
                  </div>

                  <div>

                    <div className="text-xs font-semibold text-slate-700">
                      No DXP file selected
                    </div>

                    <div className="text-[11px] text-slate-500 mt-0.5">
                      Choose a real .dxp package above to begin Stage 1.
                    </div>

                  </div>

                </div>
              )}

          </>
        ) : (

          /* Connector tab */
          <div className="py-6 space-y-4">

            <div className="p-4 bg-slate-50 rounded-lg border border-slate-200">

              <label className="text-xs font-bold text-slate-900 block mb-1">
                Enterprise Spotfire Library Folder Path:
              </label>

              <input
                type="text"
                placeholder="Enter Spotfire Server Library path"
                className="w-full text-xs font-mono p-2.5 border border-slate-300 rounded bg-white"
              />

              <div className="text-[11px] text-slate-500 mt-2">
                Spotfire Server Library connector is not configured for this demo environment.
              </div>

            </div>

            <button
              type="button"
              disabled
              className="px-5 py-2 text-xs font-bold text-white bg-slate-400 rounded shadow-xs cursor-not-allowed"
            >
              Connector Access Required
            </button>

            <p className="text-[11px] text-slate-500">
              Direct DXP upload is currently the active ingestion path.
            </p>

          </div>
        )}

      </div>

    </div>
  );
};

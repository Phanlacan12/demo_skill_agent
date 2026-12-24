{{/* Tên tài nguyên: <release>, cắt 63 ký tự */}}
{{- define "agent.fullname" -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "agent.selectorLabels" -}}
app.kubernetes.io/name: {{ .Values.agent.code }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "agent.labels" -}}
{{ include "agent.selectorLabels" . }}
app.kubernetes.io/version: {{ .Values.image.tag | quote }}
app.kubernetes.io/part-of: agent-review
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{/* Gốc URL BE gọi: publicUrl, hoặc https://<ingress.host> */}}
{{- define "agent.publicUrl" -}}
{{- if .Values.publicUrl -}}
{{- .Values.publicUrl | trimSuffix "/" -}}
{{- else if and .Values.ingress.enabled .Values.ingress.host -}}
{{- printf "%s://%s" (ternary "https" "http" .Values.ingress.tls.enabled) .Values.ingress.host -}}
{{- else -}}
{{- fail "Cần publicUrl (gốc địa chỉ BE gọi, vd http://<IP node>:<nodePort>) hoặc ingress.host" -}}
{{- end -}}
{{- end -}}

{{/* Địa chỉ BE gọi agent: <publicUrl>/<code>/<version> */}}
{{- define "agent.url" -}}
{{- printf "%s/%s/%s" (include "agent.publicUrl" .) .Values.agent.code .Values.agent.version -}}
{{- end -}}

{{- define "agent.secretName" -}}
{{- if .Values.secrets.create -}}
{{- printf "%s-secrets" (include "agent.fullname" .) -}}
{{- else -}}
{{- required "secrets.create=false thì cần secrets.existingSecret" .Values.secrets.existingSecret -}}
{{- end -}}
{{- end -}}

{{- define "agent.claimName" -}}
{{- default (printf "%s-work" (include "agent.fullname" .)) .Values.workspace.persistence.existingClaim -}}
{{- end -}}

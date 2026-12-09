from django.contrib import admin
from .models import ChatMessage, ChatQueryStat, ChatSession, ChatUsage


class ChatMessageInline(admin.TabularInline):
    model = ChatMessage
    extra = 0
    fields = ("role", "content", "question_type", "created_at")
    readonly_fields = ("role", "content", "question_type", "created_at")
    can_delete = False


@admin.register(ChatSession)
class ChatSessionAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "user", "anon_key", "created_at", "last_active_at")
    list_filter = (("user", admin.EmptyFieldListFilter),)
    search_fields = ("title", "user__username")
    readonly_fields = ("id", "user", "anon_key", "created_at", "last_active_at")
    inlines = [ChatMessageInline]


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ("session", "role", "question_type", "content_preview", "created_at")
    list_filter = ("role", "question_type")
    readonly_fields = ("created_at",)

    def content_preview(self, obj):
        return obj.content[:60]
    content_preview.short_description = "내용"


@admin.register(ChatUsage)
class ChatUsageAdmin(admin.ModelAdmin):
    list_display = ("date", "user", "requests", "input_tokens", "output_tokens", "updated_at")
    list_filter = ("date",)
    search_fields = ("user__username",)
    readonly_fields = ("user", "date", "requests", "input_tokens", "output_tokens", "updated_at")


@admin.register(ChatQueryStat)
class ChatQueryStatAdmin(admin.ModelAdmin):
    list_display = ("created_at", "intent", "topics", "domains", "level", "is_followup")
    list_filter = ("intent", "level", "date")
    readonly_fields = [f.name for f in ChatQueryStat._meta.fields]

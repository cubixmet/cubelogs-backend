# --------------------------------------------------------------------------------
#       Company Serializers (CMS and CRM)
# --------------------------------------------------------------------------------

from rest_framework import serializers
from core.utils import extract_youtube_id
from users.models import Employee
from company.models import (
    CMSContent, LMSModule, PromoVideoSection, Testimonial,
    Lead, LeadHistory
)


# ==============================================================================
# 1. CMS Serializers
# ==============================================================================

class CMSContentSerializer(serializers.ModelSerializer):
    class Meta:
        model = CMSContent
        fields = '__all__'


class LMSModuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = LMSModule
        fields = '__all__'


class PromoVideoSectionSerializer(serializers.ModelSerializer):
    embed_url = serializers.SerializerMethodField()

    class Meta:
        model = PromoVideoSection
        fields = ['id', 'title', 'description', 'youtube_url', 'embed_url', 'is_active']

    def get_embed_url(self, obj):
        video_id = extract_youtube_id(obj.youtube_url)
        if video_id:
            return f"https://www.youtube.com/embed/{video_id}?autoplay=1&mute=1&loop=1&playlist={video_id}"
        return ""


class TestimonialSerializer(serializers.ModelSerializer):
    class Meta:
        model = Testimonial
        fields = '__all__'


# ==============================================================================
# 2. CRM Serializers
# ==============================================================================


class PublicLeadSerializer(serializers.ModelSerializer):
    """Fields a public website visitor is allowed to submit. Internal workflow fields are forced."""

    class Meta:
        model = Lead
        fields = ['id', 'name', 'email', 'phone', 'companyName', 'message']
        read_only_fields = ['id']
        extra_kwargs = {
            'name': {'required': False, 'allow_null': True, 'allow_blank': True},
            'companyName': {'required': False, 'allow_null': True, 'allow_blank': True},
            'message': {'required': False, 'allow_null': True, 'allow_blank': True},
            'phone': {'required': False, 'allow_null': True, 'allow_blank': True},
        }

    def validate(self, attrs):
        name = attrs.get('name')
        if name is not None and not str(name).strip():
            raise serializers.ValidationError({'name': ['This field may not be blank.']})
        email = (attrs.get('email') or '').strip()
        if not email:
            raise serializers.ValidationError({'email': ['This field is required.']})
        attrs['email'] = email
        return attrs

    def create(self, validated_data):
        validated_data['status'] = 'New'
        validated_data['is_read'] = False
        validated_data['assigned_staff'] = None
        validated_data['read_by'] = None
        return super().create(validated_data)


class LeadSerializer(serializers.ModelSerializer):
    assigned_staff_name = serializers.SerializerMethodField()
    read_by_name = serializers.SerializerMethodField()

    class Meta:
        model = Lead
        fields = '__all__'
        extra_kwargs = {
            'name': {'required': False, 'allow_null': True, 'allow_blank': True},
            'companyName': {'required': False, 'allow_null': True, 'allow_blank': True},
            'message': {'required': False, 'allow_null': True, 'allow_blank': True},
        }

    def validate(self, attrs):
        name = attrs.get('name')
        if name is not None and not str(name).strip():
            raise serializers.ValidationError({'name': ['This field may not be blank.']})
        return attrs

    def get_assigned_staff_name(self, obj):
        if obj.assigned_staff:
            return f"{obj.assigned_staff.first_name} {obj.assigned_staff.last_name}".strip() or obj.assigned_staff.email
        return None

    def get_read_by_name(self, obj):
        if obj.read_by:
            return f"{obj.read_by.first_name} {obj.read_by.last_name}".strip() or obj.read_by.email
        return None

class LeadHistorySerializer(serializers.ModelSerializer):
    modified_by_email = serializers.SerializerMethodField()
    modified_by_name = serializers.SerializerMethodField()

    class Meta:
        model = LeadHistory
        fields = ['id', 'lead', 'modified_by', 'modified_by_email', 'modified_by_name', 'action', 'timestamp']

    def get_modified_by_email(self, obj):
        return obj.modified_by.email if obj.modified_by else None

    def get_modified_by_name(self, obj):
        if obj.modified_by:
            return f"{obj.modified_by.first_name} {obj.modified_by.last_name}".strip() or obj.modified_by.email
        return "System"

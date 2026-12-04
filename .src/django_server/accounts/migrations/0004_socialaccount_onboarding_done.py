from django.db import migrations, models


def mark_existing_onboarded(apps, schema_editor):
    """이미 교육과정이 있는 계정(직접 선택·관리자 배정·매니저)은 선택을 마친 것으로 표시."""
    SocialAccount = apps.get_model("accounts", "SocialAccount")
    SocialAccount.objects.filter(course__isnull=False).update(onboarding_done=True)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0003_course_cohort'),
    ]

    operations = [
        migrations.AddField(
            model_name='socialaccount',
            name='onboarding_done',
            field=models.BooleanField(default=False, help_text='최초 로그인 시 교육과정 선택(미지정 포함)을 마쳤는지', verbose_name='교육과정 선택 완료'),
        ),
        migrations.RunPython(mark_existing_onboarded, migrations.RunPython.noop),
    ]

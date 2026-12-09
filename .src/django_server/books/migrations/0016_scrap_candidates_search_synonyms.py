"""수집 후보 이름 변경 + 검색 동의어 표 생성.

1) KyoboCandidate(kyobo_candidates) → ScrapCandidate(scrap_candidates)
   특정 사이트 이름을 코드·DB에서 빼기 위한 이름 변경으로, 데이터는 그대로 옮겨집니다.
2) search_synonyms 생성 + 기존에 코드에 있던 한·영 동의어 36묶음을 초기값으로 넣음.
"""

import django.db.models.deletion
from django.db import migrations, models


SEED_GROUPS = [
    ("Django", "장고"), ("Python", "파이썬"), ("Java", "자바"), ("JavaScript", "자바스크립트"),
    ("TypeScript", "타입스크립트"), ("React", "리액트"), ("Vue", "뷰"), ("Spring", "스프링"),
    ("Spring Boot", "스프링 부트"), ("Docker Compose", "도커 컴포즈"), ("Kotlin", "코틀린"), ("Docker", "도커"),
    ("Kubernetes", "쿠버네티스"), ("Linux", "리눅스"), ("Git", "깃"), ("GitHub", "깃허브"),
    ("Colab", "코랩"), ("Jupyter", "주피터"), ("Lambda", "람다"), ("AWS", "아마존 웹 서비스"),
    ("Node.js", "노드"), ("Flask", "플라스크"), ("FastAPI", "패스트API"),
    ("MySQL", "마이SQL"), ("Oracle", "오라클"), ("Redis", "레디스"), ("Kafka", "카프카"),
    ("Pandas", "판다스"), ("NumPy", "넘파이"), ("TensorFlow", "텐서플로"),
    ("PyTorch", "파이토치"), ("Algorithm", "알고리즘"), ("Network", "네트워크"),
    ("정보처리기사", "정처기"), ("C++", "씨쁠쁠"), ("Go", "고랭"),
]


def seed(apps, schema_editor):
    SearchSynonym = apps.get_model("books", "SearchSynonym")
    SearchSynonym.objects.bulk_create([SearchSynonym(terms=list(g), source="seed") for g in SEED_GROUPS])


def unseed(apps, schema_editor):
    apps.get_model("books", "SearchSynonym").objects.filter(source="seed").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("books", "0015_booklist_source_url"),
    ]

    operations = [
        migrations.RenameModel(old_name="KyoboCandidate", new_name="ScrapCandidate"),
        migrations.AlterModelTable(name="scrapcandidate", table="scrap_candidates"),
        migrations.AlterModelOptions(
            name="scrapcandidate",
            options={
                "ordering": ["book_list", "created_at"],
                "verbose_name": "수집 후보 도서",
                "verbose_name_plural": "수집 후보 도서",
            },
        ),
        migrations.AlterField(
            model_name="scrapcandidate",
            name="book_list",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="scrap_candidates",
                to="books.booklist",
                verbose_name="도서 정보",
            ),
        ),
        migrations.AlterField(
            model_name="scrapcandidate",
            name="href",
            field=models.URLField(max_length=1000, verbose_name="외부 도서 사이트 링크"),
        ),
        migrations.AlterField(
            model_name="booklist",
            name="source_url",
            field=models.URLField(blank=True, help_text="외부 도서 사이트 등 도서 정보를 수집한 원본 링크",
                                  max_length=1000, verbose_name="수집 출처 URL"),
        ),

        migrations.CreateModel(
            name='SearchSynonym',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('terms', models.JSONField(default=list, verbose_name='표기 목록')),
                ('source', models.CharField(choices=[('seed', '초기값'), ('ai', 'AI 추출'), ('manual', '직접 입력')], default='manual', max_length=10, verbose_name='출처')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': '검색 동의어',
                'verbose_name_plural': '검색 동의어',
                'db_table': 'search_synonyms',
                'ordering': ['id'],
            },
        ),
        migrations.RunPython(seed, unseed),
    ]

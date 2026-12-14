### Yamouzin Migration

Yamouzin Migration To ERPNext

### Installation

You can install this app using the [bench](https://github.com/frappe/bench) CLI:

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch develop
bench install-app yamouzin_migration
```

### Contributing

This app uses `pre-commit` for code formatting and linting. Please [install pre-commit](https://pre-commit.com/#installation) and enable it for this repository:

```bash
cd apps/yamouzin_migration
pre-commit install
```

Pre-commit is configured to use the following tools for checking and formatting your code:

- ruff
- eslint
- prettier
- pyupgrade

### License

mit


schema_extractor.py

특정 DocType 추출
```py
bench --site development.localhost execute \
    yamouzin_migration.schema_extractor.export_one \
    --kwargs '{"doctype":"Supplier"}'
```

특정 DocType 추출
```
bench --site development.localhost execute \
    yamouzin_migration.schema_extractor.export_all
```

표준 DocType만 추출
```
bench --site development.localhost execute \
    yamouzin_migration.schema_extractor.export_all \
    --kwargs '{"include_custom":false}'
```

mapping_generator.py

Mapping 파일 생성
```py
bench --site development.localhost execute \
    yamouzin_migration.mapping_generator.run \
    --kwargs '{"doctype":"Supplier","csv_file":"supplier.csv","source_key":"src_key"}'
```

migration_loader.py

저장 없는 검증 실행
```py
bench --site development.localhost execute \
    yamouzin_migration.migration_loader.run \
    --kwargs '{"doctype":"Supplier","dry_run":True}'
```

실제 데이터 저장
```py
bench --site development.localhost execute \
    yamouzin_migration.migration_loader.run \
    --kwargs '{"doctype":"Supplier","dry_run":False,"commit_every":1}'
```
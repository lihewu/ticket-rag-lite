"""文件扩展名和统一解析入口。"""
from src.parsers import docx_parser, md_parser, shell_parser, sql_parser, xlsx_parser, yaml_parser

PARSERS = {
    ".md": md_parser.parse,
    ".docx": docx_parser.parse,
    ".sh": shell_parser.parse,
    ".xlsx": xlsx_parser.parse,
    ".sql": sql_parser.parse,
    ".yaml": yaml_parser.parse,
    ".yml": yaml_parser.parse,
}

CREATE TABLE IF NOT EXISTS yk_charter_doc (
    docNo INT NOT NULL AUTO_INCREMENT COMMENT '헌장/규정 문서번호',
    sortNo INT NOT NULL DEFAULT 0 COMMENT '목록 정렬순서',
    docCategory VARCHAR(50) NOT NULL DEFAULT '지구 규정' COMMENT '문서구분',
    docTitle VARCHAR(255) NOT NULL COMMENT '문서명',
    currentVersionNo INT DEFAULT NULL COMMENT '현재 게시중인 버전번호',
    regDate DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    modDate DATETIME DEFAULT NULL,
    attrib VARCHAR(10) NOT NULL DEFAULT '1000010000',
    PRIMARY KEY (docNo),
    KEY idx_yk_charter_doc_sort (attrib, sortNo, docNo)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS yk_charter_version (
    versionNo INT NOT NULL AUTO_INCREMENT COMMENT '버전번호',
    docNo INT NOT NULL COMMENT '헌장/규정 문서번호',
    versionLabel VARCHAR(80) NOT NULL COMMENT '버전명(예: 2022.03.26 개정, v1.0)',
    revisionDate VARCHAR(50) DEFAULT NULL COMMENT '개정일/시행일',
    revisionHistoryText TEXT DEFAULT NULL COMMENT '개정 연혁 목록',
    revisionNote VARCHAR(500) DEFAULT NULL COMMENT '개정 사유/메모',
    contentHtml LONGTEXT NOT NULL COMMENT '본문 HTML',
    status ENUM('DRAFT', 'PUBLISHED', 'ARCHIVED') NOT NULL DEFAULT 'PUBLISHED' COMMENT '버전 상태',
    createdBy INT DEFAULT NULL COMMENT '작성자 userNo',
    regDate DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    modDate DATETIME DEFAULT NULL,
    attrib VARCHAR(10) NOT NULL DEFAULT '1000010000',
    PRIMARY KEY (versionNo),
    KEY idx_yk_charter_ver_doc (docNo, attrib, status, versionNo),
    CONSTRAINT fk_yk_charter_ver_doc
        FOREIGN KEY (docNo) REFERENCES yk_charter_doc (docNo) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

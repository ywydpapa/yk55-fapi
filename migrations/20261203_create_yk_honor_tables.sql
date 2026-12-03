CREATE TABLE IF NOT EXISTS yk_honor_donor (
    donorNo INT NOT NULL AUTO_INCREMENT COMMENT '명단번호',
    donorType VARCHAR(16) NOT NULL COMMENT '구분(LIFE, MJF, HALL, SCHOLAR, WORLD)',
    clubNo INT DEFAULT NULL COMMENT '클럽번호(선택)',
    clubName VARCHAR(100) NOT NULL DEFAULT '' COMMENT '클럽명',
    memberNo INT DEFAULT NULL COMMENT '회원번호(선택)',
    memberName VARCHAR(100) NOT NULL COMMENT '회원명',
    amount BIGINT NOT NULL DEFAULT 0 COMMENT '개인별 기부금액',
    currency VARCHAR(8) NOT NULL DEFAULT 'KRW' COMMENT '통화(KRW, USD)',
    memo VARCHAR(500) DEFAULT NULL COMMENT '비고',
    sortNo INT NOT NULL DEFAULT 0 COMMENT '정렬순서',
    regDate DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    modDate DATETIME DEFAULT NULL,
    attrib VARCHAR(10) NOT NULL DEFAULT '1000010000',
    PRIMARY KEY (donorNo),
    KEY idx_yk_honor_donor_type_club (donorType, attrib, clubName, sortNo),
    KEY idx_yk_honor_donor_clubno (clubNo)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS yk_convention (
    convNo INT NOT NULL AUTO_INCREMENT COMMENT '대회번호',
    convType VARCHAR(10) NOT NULL COMMENT '대회구분(INTL, OSEAL)',
    roundNo INT NOT NULL DEFAULT 0 COMMENT '회차번호',
    roundTitle VARCHAR(150) NOT NULL COMMENT '회차/대회명',
    eventYear VARCHAR(50) DEFAULT NULL COMMENT '개최연도/기간',
    location VARCHAR(200) DEFAULT NULL COMMENT '개최지',
    sketchContent LONGTEXT DEFAULT NULL COMMENT '스케치 내용',
    regDate DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    modDate DATETIME DEFAULT NULL,
    attrib VARCHAR(10) NOT NULL DEFAULT '1000010000',
    PRIMARY KEY (convNo),
    KEY idx_yk_convention_type_round (convType, attrib, roundNo)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS yk_convention_member (
    cmNo INT NOT NULL AUTO_INCREMENT COMMENT '참가자번호',
    convNo INT NOT NULL COMMENT '대회번호',
    clubNo INT DEFAULT NULL COMMENT '클럽번호(선택)',
    clubName VARCHAR(100) NOT NULL DEFAULT '' COMMENT '클럽명',
    memberNo INT DEFAULT NULL COMMENT '회원번호(선택)',
    memberName VARCHAR(100) NOT NULL COMMENT '회원명',
    roleTitle VARCHAR(100) DEFAULT NULL COMMENT '직책/비고',
    sortNo INT NOT NULL DEFAULT 0 COMMENT '정렬순서',
    regDate DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    modDate DATETIME DEFAULT NULL,
    attrib VARCHAR(10) NOT NULL DEFAULT '1000010000',
    PRIMARY KEY (cmNo),
    KEY idx_yk_conv_member_conv (convNo, attrib, sortNo),
    CONSTRAINT fk_yk_conv_member_conv
        FOREIGN KEY (convNo) REFERENCES yk_convention (convNo) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS yk_convention_photo (
    photoNo INT NOT NULL AUTO_INCREMENT COMMENT '사진번호',
    convNo INT NOT NULL COMMENT '대회번호',
    fileName VARCHAR(255) NOT NULL COMMENT '저장파일명',
    caption VARCHAR(300) DEFAULT NULL COMMENT '사진설명',
    sortNo INT NOT NULL DEFAULT 0 COMMENT '정렬순서',
    regDate DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    attrib VARCHAR(10) NOT NULL DEFAULT '1000010000',
    PRIMARY KEY (photoNo),
    KEY idx_yk_conv_photo_conv (convNo, attrib, sortNo),
    CONSTRAINT fk_yk_conv_photo_conv
        FOREIGN KEY (convNo) REFERENCES yk_convention (convNo) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

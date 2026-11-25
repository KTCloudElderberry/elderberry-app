pipeline {
    agent any

    options {
        timestamps()                 // 로그에 시간 표시
        disableConcurrentBuilds()    // 같은 브랜치는 한 번에 하나만 (GitOps 커밋 충돌 방지)
    }

    environment {
        PIP_ROOT_USER_ACTION = 'ignore'          // 컨테이너 안에서 root 경고 숨김
        PIP_DISABLE_PIP_VERSION_CHECK = '1'      // pip 새 버전 안내 숨김
        IMAGE = 'ghcr.io/ktcloudelderberry/coupon-app'
        GITOPS_REPO = 'git@github.com:KTCloudElderberry/elderberry-gitops.git'
        // 검사 도구는 digest까지 고정 (태그는 덮어쓸 수 있음)
        TRIVY_IMAGE = 'aquasec/trivy:0.69.3@sha256:bcc376de8d77cfe086a917230e818dc9f8528e3c852f7b1aff648949b6258d1c'
        GITLEAKS_IMAGE = 'ghcr.io/gitleaks/gitleaks:v8.18.4@sha256:75bdb2b2f4db213cde0b8295f13a88d6b333091bbfbf3012a4e083d00d31caba'
    }

    stages {
        // 1. Lint: 비밀 정보 검사 + 코드 스타일 검사 (코드를 실행하지 않고 읽어서 검사)
        stage('Lint') {
            steps {
                sh 'rm -rf .ci-venv gitops image.tar'   // 이전 빌드에서 남은 작업 파일 정리

                script {
                    // 1-1. 비밀 정보 검사: 토큰·키가 코드에 있으면 실패
                    docker.image(env.GITLEAKS_IMAGE).inside('--entrypoint=') {
                        sh 'gitleaks detect --source . --no-git --config .gitleaks.toml --redact -v'
                    }

                    // 1-2. 의존성 설치 (가상환경을 한 번 만들고 Test에서도 그대로 사용) + 코드 스타일 검사
                    docker.image('python:3.11-slim').inside {
                        sh '''
                            python -m venv .ci-venv
                            .ci-venv/bin/pip install --quiet -r apps/coupon/requirements.txt -r apps/coupon/requirements-dev.txt
                        '''
                        dir('apps/coupon') {
                            sh '../../.ci-venv/bin/ruff check .'
                        }
                    }
                }
            }
        }

        // 2. Test: 빌드마다 전용 네트워크에 임시 PostgreSQL을 띄워 테스트 (호스트 포트를 열지 않음)
        stage('Test') {
            steps {
                script {
                    def net = "ci-${env.BUILD_TAG}".replaceAll('[^a-zA-Z0-9_.-]', '-')
                    sh "docker network create ${net}"
                    try {
                        docker.image('postgres:16').withRun(
                            "--network ${net} --network-alias db " +
                            "-e POSTGRES_USER=coupon -e POSTGRES_PASSWORD=coupon -e POSTGRES_DB=coupon"
                        ) { db ->
                            // DB 준비될 때까지 대기
                            docker.image('postgres:16').inside("--network ${net}") {
                                sh 'for i in $(seq 1 30); do pg_isready -h db -U coupon && exit 0; sleep 2; done; exit 1'
                            }
                            // 같은 네트워크에서 테스트 실행 (TEST_DATABASE_URL이 없으면 테스트가 전부 skip됨)
                            docker.image('python:3.11-slim').inside("--network ${net}") {
                                dir('apps/coupon') {
                                    withEnv(['TEST_DATABASE_URL=postgresql://coupon:coupon@db:5432/coupon']) {
                                        sh '../../.ci-venv/bin/python -m pytest -v'
                                    }
                                }
                            }
                        }
                    } finally {
                        sh "docker network rm ${net} || true"
                    }
                }
            }
        }

        // 3. Build: Docker 이미지 생성
        stage('Build') {
            steps {
                script {
                    env.TAG = env.GIT_COMMIT.take(7)   // 이미지 태그 = 커밋 해시 앞 7자리
                }
                dir('apps/coupon') {
                    sh 'docker build --pull -t $IMAGE:$TAG .'
                }
            }
        }

        // 4. Image Scan: 이미지 취약점 검사
        stage('Image Scan') {
            steps {
                // 이미지를 파일로 저장해서 검사 (Trivy에 Docker 소켓을 주지 않음)
                sh 'docker save $IMAGE:$TAG -o image.tar'
                script {
                    docker.image(env.TRIVY_IMAGE).inside('--entrypoint=') {
                        // 처음에는 보고만 함 (--exit-code 0). 결과 정리 후 1로 바꿔 실제로 차단
                        sh '''
                            trivy image --input image.tar \
                              --severity HIGH,CRITICAL --ignore-unfixed \
                              --exit-code 0 --no-progress \
                              --cache-dir /var/jenkins_home/.trivy-cache
                        '''
                    }
                }
            }
            post {
                always {
                    sh 'rm -f image.tar'
                }
            }
        }

        // 5. Push: GHCR에 이미지 업로드 (main만)
        stage('Push') {
            when { branch 'main' }   // main에 합쳐졌을 때만 (PR에서는 Image Scan까지만)
            steps {
                withCredentials([usernamePassword(credentialsId: 'ghcr-push',
                                                  usernameVariable: 'GHCR_USER',
                                                  passwordVariable: 'GHCR_TOKEN')]) {
                    sh 'echo "$GHCR_TOKEN" | docker login ghcr.io -u "$GHCR_USER" --password-stdin'
                    sh 'docker push $IMAGE:$TAG'
                }
            }
            post {
                always {
                    sh 'docker logout ghcr.io || true'   // 로그인 정보를 Jenkins에 남기지 않음
                }
            }
        }

        // 6. Update GitOps: GitOps 저장소의 이미지 태그 갱신 (실제 배포는 Argo CD가 감지해 수행)
        stage('Update GitOps') {
            when { branch 'main' }
            steps {
                dir('gitops') {
                    deleteDir()   // 이전 빌드에서 받은 GitOps 저장소 정리
                }
                dir('gitops') {
                    sshagent(['gitops-deploy-key']) {
                        sh '''
                            export GIT_SSH_COMMAND="ssh -o StrictHostKeyChecking=accept-new"
                            git clone --depth 1 "$GITOPS_REPO" .

                            # 이미지 태그 변경
                            sed -i "s/^\\(\\s*newTag:\\).*/\\1 $TAG/" apps/coupon/base/kustomization.yaml
                            git diff

                            git config user.name "jenkins"
                            git config user.email "jenkins@elderberry.local"
                            git add apps/coupon/base/kustomization.yaml
                            if git diff --cached --quiet; then
                                echo "변경 없음"
                                exit 0
                            fi
                            git commit -m "deploy: coupon-app $TAG"
                            git push origin HEAD:main
                        '''
                    }
                }
            }
        }
    }
}

pipeline {
    agent any

    options {
        timestamps()                 // 로그에 시간 표시
        disableConcurrentBuilds()    // 같은 브랜치는 한 번에 하나씩 (GitOps 커밋 충돌 방지)
    }

    environment {
        PIP_ROOT_USER_ACTION = 'ignore'          // 컨테이너 안이라 root 경고 숨김
        PIP_DISABLE_PIP_VERSION_CHECK = '1'      // pip 새 버전 안내 숨김
        IMAGE = 'ghcr.io/ktcloudelderberry/coupon-app'
        GITOPS_REPO = 'git@github.com:KTCloudElderberry/elderberry-gitops.git'
    }

    stages {
        stage('Lint') {
            agent {
                docker {
                    image 'python:3.11-slim'
                    reuseNode true   // 실행기를 새로 잡지 않고 지금 것을 그대로 사용
                }
            }
            steps {
                dir('apps/coupon') {
                    sh 'pip install --quiet -r requirements-dev.txt'
                    sh 'ruff check .'
                }
            }
        }

        stage('Test') {
            steps {
                script {
                    // 빌드마다 전용 네트워크를 만들어 테스트 DB와 앱을 연결 (호스트 포트는 열지 않음)
                    def net = "ci-${env.BUILD_TAG}".replaceAll('[^a-zA-Z0-9_.-]', '-')
                    sh "docker network create ${net}"
                    try {
                        // 테스트용 DB (GitHub Actions의 services: postgres 역할)
                        docker.image('postgres:16').withRun(
                            "--network ${net} --network-alias db " +
                            "-e POSTGRES_USER=coupon -e POSTGRES_PASSWORD=coupon -e POSTGRES_DB=coupon"
                        ) { db ->
                            // DB 준비될 때까지 대기
                            docker.image('postgres:16').inside("--network ${net}") {
                                sh 'for i in $(seq 1 30); do pg_isready -h db -U coupon && exit 0; sleep 2; done; exit 1'
                            }
                            // 같은 네트워크에서 테스트 실행
                            docker.image('python:3.11-slim').inside("--network ${net}") {
                                dir('apps/coupon') {
                                    sh 'pip install --quiet -r requirements.txt -r requirements-dev.txt'
                                    // 없으면 테스트가 전부 skip됨
                                    withEnv(['TEST_DATABASE_URL=postgresql://coupon:coupon@db:5432/coupon']) {
                                        sh 'python -m pytest -v'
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

        stage('Build') {
            steps {
                script {
                    // 태그는 커밋 해시 앞 7자리
                    env.TAG = env.GIT_COMMIT.take(7)
                }
                dir('apps/coupon') {
                    sh 'docker build -t $IMAGE:$TAG .'
                }
            }
        }

        stage('Push') {
            when { branch 'main' }   // main에 합쳐졌을 때만 (PR에서는 빌드까지만)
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

        stage('Update GitOps') {
            when { branch 'main' }   // main에 합쳐졌을 때만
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